"""Telegram Bot API notifier for hot B2B leads."""

from __future__ import annotations

import html
from typing import ClassVar

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt

from app.core.config import Settings
from app.core.http import (
    build_retry_wait,
    is_retryable_http_error,
    redact_secrets,
    sanitize_http_error,
    validate_http_url,
)
from app.core.logging import get_logger
from app.notifiers.base import BaseNotifier, NotificationResult, register_notifier
from app.schemas.lead import HotLeadPayload

logger = get_logger(__name__)

_TELEGRAM_MAX_MESSAGE_LEN = 4096


def _escape_within_limit(text: str, max_escaped_len: int) -> str:
    """Escape text for Telegram HTML while keeping the escaped output within max_escaped_len."""
    if max_escaped_len <= 0 or not text:
        return ""
    escaped = html.escape(text)
    if len(escaped) <= max_escaped_len:
        return escaped

    if max_escaped_len <= 3:
        return "." * max_escaped_len

    low, high = 0, len(text)
    best = "..."
    while low <= high:
        mid = (low + high) // 2
        candidate = html.escape(text[:mid].rstrip()) + "..."
        if len(candidate) <= max_escaped_len:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    return best


class TelegramNotifier(BaseNotifier):
    """Send HTML-formatted hot-lead alerts to a Telegram chat via Bot API."""

    channel_name: ClassVar[str] = "telegram"

    def __init__(
        self,
        *,
        bot_token: str,
        chat_id: str,
        max_attempts: int = 3,
        retry_min_wait: float = 1.0,
        retry_max_wait: float = 8.0,
        max_retry_after_seconds: float = 30.0,
    ) -> None:
        self._bot_token = bot_token
        self._chat_id = chat_id
        self._max_attempts = max_attempts
        self._retry_min_wait = retry_min_wait
        self._retry_max_wait = retry_max_wait
        self._max_retry_after_seconds = max_retry_after_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> TelegramNotifier | None:
        """Return a TelegramNotifier when both bot token and chat ID are configured."""
        if not settings.telegram_bot_token or not settings.telegram_chat_id:
            return None
        return cls(
            bot_token=settings.telegram_bot_token.get_secret_value(),
            chat_id=settings.telegram_chat_id,
        )

    @staticmethod
    def format_message(lead: HotLeadPayload) -> str:
        """Render a balanced HTML alert guaranteed to fit Telegram's 4096-character limit."""
        score = lead.score if lead.score is not None else "?"
        source = _escape_within_limit(lead.source, 60)
        channel = _escape_within_limit(lead.source_channel or lead.source, 120)
        title = _escape_within_limit(lead.title[:220], 350)
        pain = _escape_within_limit((lead.pain_summary or "N/A")[:600], 900)
        budget = _escape_within_limit((lead.budget_stage_estimate or "N/A")[:200], 300)

        safe_url = validate_http_url(lead.url)
        if safe_url is not None:
            escaped_url = html.escape(safe_url, quote=True)
            link_section = f'<a href="{escaped_url}">Open Original Post</a>'
            if len(link_section) > 1200:
                link_section = "Original post link unavailable (URL too long)"
        else:
            link_section = "Original post link unavailable"

        base_message = (
            f"<b>Hot Robomate Lead (Score: {score}/10)</b>\n"
            f"<b>Source:</b> {source} | {channel}\n"
            f"<b>Title:</b> {title}\n\n"
            f"<b>Pain / Need:</b> {pain}\n"
            f"<b>Budget / Stage:</b> {budget}"
        )
        footer = f"\n\n{link_section}"

        pitch_wrapper = "\n\n<b>Draft Pitch:</b>\n<pre></pre>"
        remaining_for_pitch = (
            _TELEGRAM_MAX_MESSAGE_LEN - len(base_message) - len(footer) - len(pitch_wrapper)
        )
        if lead.pitch_draft and remaining_for_pitch >= 24:
            pitch = _escape_within_limit(lead.pitch_draft[:1400], min(1800, remaining_for_pitch))
            pitch_section = f"\n\n<b>Draft Pitch:</b>\n<pre>{pitch}</pre>" if pitch else ""
        else:
            pitch_section = ""

        return f"{base_message}{pitch_section}{footer}"

    async def send(self, client: httpx.AsyncClient, lead: HotLeadPayload) -> NotificationResult:
        """Deliver a single hot lead alert to Telegram without leaking the bot token."""
        endpoint = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": self.format_message(lead),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        retry_wait = build_retry_wait(
            min_wait=self._retry_min_wait,
            max_wait=self._retry_max_wait,
            max_retry_after_seconds=self._max_retry_after_seconds,
        )

        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._max_attempts),
                wait=retry_wait,
                retry=retry_if_exception(is_retryable_http_error),
                reraise=True,
            ):
                with attempt:
                    response = await client.post(endpoint, json=payload)
                    response.raise_for_status()
                    data = response.json()
                    if isinstance(data, dict) and data.get("ok") is False:
                        desc = redact_secrets(
                            str(data.get("description") or "Telegram API returned ok=false"),
                            (self._bot_token,),
                        )[:500]
                        logger.warning("Telegram API rejected lead %s: %s", lead.id, desc)
                        return NotificationResult(
                            channel=self.channel_name,
                            success=False,
                            error_message=desc,
                        )
                    message_id = (
                        data.get("result", {}).get("message_id") if isinstance(data, dict) else None
                    )
                    return NotificationResult(
                        channel=self.channel_name,
                        success=True,
                        external_record_id=str(message_id) if message_id is not None else None,
                    )
        except httpx.HTTPError as exc:
            safe_error = sanitize_http_error(
                exc,
                service_name="Telegram",
                secrets_to_redact=(self._bot_token,),
            )
            logger.warning("Telegram delivery failed for lead %s: %s", lead.id, safe_error)
            return NotificationResult(
                channel=self.channel_name,
                success=False,
                error_message=safe_error,
            )

        return NotificationResult(
            channel=self.channel_name,
            success=False,
            error_message="Unexpected Telegram retry termination.",
        )


register_notifier("telegram", TelegramNotifier.from_settings)
