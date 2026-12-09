"""Airtable REST API notifier protected by dual-tier rate limiting and 429 retries."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar
from urllib.parse import quote

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt

from app.core.config import Settings
from app.core.http import (
    build_retry_wait,
    is_retryable_http_error,
    sanitize_http_error,
    validate_http_url,
)
from app.core.logging import get_logger
from app.core.rate_limit import AirtableRateLimiter
from app.notifiers.base import BaseNotifier, NotificationResult, register_notifier
from app.schemas.lead import HotLeadPayload

logger = get_logger(__name__)

_AIRTABLE_MAX_BATCH_SIZE = 10
_SHARED_LIMITERS: dict[tuple[float, float], AirtableRateLimiter] = {}


def get_shared_airtable_limiter(
    *,
    base_rps: float = 5.0,
    pat_rps: float = 50.0,
) -> AirtableRateLimiter:
    """Return a shared loop-safe AirtableRateLimiter keyed by configured RPS thresholds."""
    key = (base_rps, pat_rps)
    limiter = _SHARED_LIMITERS.get(key)
    if limiter is None:
        limiter = AirtableRateLimiter(base_rps=base_rps, pat_rps=pat_rps)
        _SHARED_LIMITERS[key] = limiter
    return limiter


class AirtableNotifier(BaseNotifier):
    """Create lead records in Airtable while respecting 5 RPS/base and 50 RPS/PAT limits."""

    channel_name: ClassVar[str] = "airtable"

    def __init__(
        self,
        *,
        api_key: str,
        base_id: str,
        table_name: str = "Leads",
        rate_limiter: AirtableRateLimiter | None = None,
        base_rps: float = 5.0,
        pat_rps: float = 50.0,
        max_attempts: int = 4,
        retry_min_wait: float = 1.0,
        retry_max_wait: float = 16.0,
        max_retry_after_seconds: float = 35.0,
    ) -> None:
        self._api_key = api_key
        self._base_id = base_id
        self._table_name = table_name
        self._rate_limiter = (
            rate_limiter
            if rate_limiter is not None
            else get_shared_airtable_limiter(base_rps=base_rps, pat_rps=pat_rps)
        )
        self._max_attempts = max_attempts
        self._retry_min_wait = retry_min_wait
        self._retry_max_wait = retry_max_wait
        self._max_retry_after_seconds = max_retry_after_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        rate_limiter: AirtableRateLimiter | None = None,
    ) -> AirtableNotifier | None:
        """Return an AirtableNotifier when PAT and Base ID are configured."""
        if not settings.airtable_api_key or not settings.airtable_base_id:
            return None
        return cls(
            api_key=settings.airtable_api_key.get_secret_value(),
            base_id=settings.airtable_base_id,
            table_name=settings.airtable_table_name,
            rate_limiter=rate_limiter,
            base_rps=settings.airtable_base_rps,
            pat_rps=settings.airtable_pat_rps,
        )

    @property
    def _endpoint(self) -> str:
        encoded_table = quote(self._table_name, safe="")
        return f"https://api.airtable.com/v0/{self._base_id}/{encoded_table}"

    @staticmethod
    def build_fields(lead: HotLeadPayload) -> dict[str, Any]:
        """Map an ORM Lead record into Airtable table column values."""
        return {
            "Title": lead.title[:500],
            "Source": lead.source,
            "Channel": lead.source_channel or lead.source,
            "Author": lead.author or "",
            "Score": lead.score,
            "CRM Status": str(lead.crm_status.value),
            "Pain Summary": lead.pain_summary or "",
            "Budget Stage": lead.budget_stage_estimate or "",
            "Pitch Draft": lead.pitch_draft or "",
            "Post URL": validate_http_url(lead.url) or "",
            "External ID": lead.external_id,
            "Published At": lead.published_at.isoformat(),
        }

    async def _post_records(
        self,
        client: httpx.AsyncClient,
        records: list[dict[str, Any]],
    ) -> list[str]:
        """Send up to 10 records to Airtable under dual-tier rate limiting and retries."""
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {"records": records, "typecast": True}
        retry_wait = build_retry_wait(
            min_wait=self._retry_min_wait,
            max_wait=self._retry_max_wait,
            max_retry_after_seconds=self._max_retry_after_seconds,
        )

        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=retry_wait,
            retry=retry_if_exception(is_retryable_http_error),
            reraise=True,
        ):
            with attempt:
                await self._rate_limiter.acquire(
                    api_key=self._api_key,
                    base_id=self._base_id,
                )
                response = await client.post(self._endpoint, json=payload, headers=headers)
                response.raise_for_status()
                body = response.json()
                created = body.get("records", []) if isinstance(body, dict) else []
                return [
                    str(rec["id"]) for rec in created if isinstance(rec, dict) and rec.get("id")
                ]
        return []

    async def send(self, client: httpx.AsyncClient, lead: HotLeadPayload) -> NotificationResult:
        """Create a single lead record in Airtable."""
        try:
            record_ids = await self._post_records(
                client,
                [{"fields": self.build_fields(lead)}],
            )
            return NotificationResult(
                channel=self.channel_name,
                success=True,
                external_record_id=record_ids[0] if record_ids else None,
            )
        except httpx.HTTPError as exc:
            safe_error = sanitize_http_error(
                exc,
                service_name="Airtable",
                secrets_to_redact=(self._api_key, self._base_id),
            )
            logger.warning("Airtable delivery failed for lead %s: %s", lead.id, safe_error)
            return NotificationResult(
                channel=self.channel_name,
                success=False,
                error_message=safe_error,
            )

    async def send_batch(
        self,
        client: httpx.AsyncClient,
        leads: Sequence[HotLeadPayload],
    ) -> list[NotificationResult]:
        """Deliver leads in Airtable-compliant batches of up to 10 records per request."""
        results: list[NotificationResult] = []
        for idx in range(0, len(leads), _AIRTABLE_MAX_BATCH_SIZE):
            chunk = list(leads[idx : idx + _AIRTABLE_MAX_BATCH_SIZE])
            records = [{"fields": self.build_fields(lead)} for lead in chunk]
            try:
                record_ids = await self._post_records(client, records)
                for offset, _lead in enumerate(chunk):
                    rec_id = record_ids[offset] if offset < len(record_ids) else None
                    results.append(
                        NotificationResult(
                            channel=self.channel_name,
                            success=True,
                            external_record_id=rec_id,
                        )
                    )
            except httpx.HTTPError as exc:
                safe_error = sanitize_http_error(
                    exc,
                    service_name="Airtable",
                    secrets_to_redact=(self._api_key, self._base_id),
                )
                logger.warning(
                    "Airtable batch delivery failed (%d records): %s",
                    len(chunk),
                    safe_error,
                )
                for _lead in chunk:
                    results.append(
                        NotificationResult(
                            channel=self.channel_name,
                            success=False,
                            error_message=safe_error,
                        )
                    )
        return results


register_notifier("airtable", AirtableNotifier.from_settings)
