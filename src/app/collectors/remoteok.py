"""RemoteOK public JSON API collector for remote tech & AI hiring demand."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from app.collectors.base import (
    BaseCollector,
    RawPost,
    clean_html_text,
    is_retryable_http_error,
    register_collector,
)
from app.core.config import Settings
from app.core.http import sanitize_http_error, validate_http_url
from app.core.logging import get_logger

logger = get_logger(__name__)


class RemoteOKCollector(BaseCollector):
    """Fetch recent remote job listings from RemoteOK's keyless JSON API."""

    source_name: ClassVar[str] = "remoteok"

    def __init__(
        self,
        *,
        api_url: str = "https://remoteok.com/api",
        user_agent: str = "RobomateLeadGen/0.1 (B2B AI automation monitor)",
        max_jobs: int = 100,
        max_attempts: int = 3,
        retry_min_wait: float = 1.0,
        retry_max_wait: float = 8.0,
    ) -> None:
        self._api_url = api_url
        self._user_agent = user_agent
        self._max_jobs = max_jobs
        self._max_attempts = max_attempts
        self._retry_min_wait = retry_min_wait
        self._retry_max_wait = retry_max_wait

    @classmethod
    def from_settings(cls, settings: Settings) -> RemoteOKCollector:
        """Build a RemoteOKCollector from application settings."""
        return cls(
            api_url=settings.remoteok_api_url,
            user_agent=settings.remoteok_user_agent,
            max_jobs=settings.remoteok_max_jobs,
        )

    async def _fetch_feed(self, client: httpx.AsyncClient) -> list[Any]:
        """Request the RemoteOK JSON feed with custom User-Agent and transient retries."""
        headers = {
            "User-Agent": self._user_agent,
            "Accept": "application/json",
        }
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(
                multiplier=1,
                min=self._retry_min_wait,
                max=self._retry_max_wait,
            ),
            retry=retry_if_exception(is_retryable_http_error),
            reraise=True,
        ):
            with attempt:
                response = await client.get(self._api_url, headers=headers)
                response.raise_for_status()
                payload = response.json()
                return payload if isinstance(payload, list) else []
        return []

    @staticmethod
    def _parse_timestamp(item: dict[str, Any]) -> datetime | None:
        """Parse RemoteOK epoch timestamp or ISO date string into timezone-aware UTC."""
        epoch = item.get("epoch")
        if isinstance(epoch, (int, float)):
            try:
                return datetime.fromtimestamp(float(epoch), tz=UTC)
            except (ValueError, OverflowError, OSError):
                return None
        if isinstance(epoch, str) and epoch.strip():
            try:
                return datetime.fromtimestamp(float(epoch.strip()), tz=UTC)
            except (ValueError, OverflowError, OSError):
                pass

        raw_date = item.get("date")
        if isinstance(raw_date, str) and raw_date.strip():
            try:
                parsed = datetime.fromisoformat(raw_date.strip().replace("Z", "+00:00"))
                return (
                    parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
                )
            except ValueError:
                return None

        return None

    def _parse_job(
        self,
        item: dict[str, Any],
        *,
        since: datetime,
    ) -> RawPost | None:
        """Normalize a single RemoteOK job object, skipping invalid or stale entries."""
        external_id = str(item.get("id") or "").strip()
        position = str(item.get("position") or "").strip()
        if not external_id or not position:
            return None

        published_at = self._parse_timestamp(item)
        if published_at is None or published_at < since:
            return None

        company = str(item.get("company") or "").strip() or None
        title = f"{position} at {company}"[:500] if company else position[:500]
        body = clean_html_text(item.get("description"))

        raw_tags = item.get("tags") or []
        tags = (
            [str(tag).strip() for tag in raw_tags if str(tag).strip()]
            if isinstance(raw_tags, list)
            else []
        )

        raw_url = str(item.get("url") or item.get("apply_url") or "").strip()
        if raw_url.startswith("/"):
            raw_url = f"https://remoteok.com{raw_url}"
        url = validate_http_url(raw_url) or f"https://remoteok.com/remote-jobs/{external_id}"

        return RawPost(
            source=self.source_name,
            source_channel="RemoteOK",
            external_id=external_id,
            url=url[:1024],
            author=company[:150] if company else None,
            title=title,
            body=body,
            published_at=published_at,
            raw_metadata={
                "company": company,
                "position": position,
                "tags": tags,
                "apply_url": item.get("apply_url"),
                "location": item.get("location"),
                "salary_min": item.get("salary_min"),
                "salary_max": item.get("salary_max"),
            },
        )

    async def fetch_posts(
        self,
        client: httpx.AsyncClient,
        *,
        since: datetime,
    ) -> list[RawPost]:
        """Collect recent RemoteOK listings, skipping the mandatory data[0] disclaimer."""
        since_utc = since.replace(tzinfo=UTC) if since.tzinfo is None else since.astimezone(UTC)

        try:
            payload = await self._fetch_feed(client)
        except httpx.HTTPError as exc:
            logger.warning(
                "RemoteOK feed fetch failed: %s",
                sanitize_http_error(exc, service_name="RemoteOK"),
            )
            return []

        if len(payload) <= 1:
            logger.info("RemoteOK collector returned no job entries after disclaimer.")
            return []

        # RemoteOK always returns a legal disclaimer object at index 0.
        items = payload[1:]
        seen_ids: set[str] = set()
        posts: list[RawPost] = []

        for item in items:
            if not isinstance(item, dict):
                continue
            parsed = self._parse_job(item, since=since_utc)
            if parsed is None or parsed.external_id in seen_ids:
                continue
            seen_ids.add(parsed.external_id)
            posts.append(parsed)
            if len(posts) >= self._max_jobs:
                break

        logger.info("RemoteOK collector fetched %d unique recent jobs.", len(posts))
        return posts


register_collector("remoteok", RemoteOKCollector.from_settings)
