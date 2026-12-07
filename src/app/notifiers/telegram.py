"""Telegram Bot API notifier for hot B2B leads."""

from __future__ import annotations

import html
from typing import ClassVar

import httpx
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.collectors.base import is_retryable_http_error
from app.core.config import Settings
from app.core.logging import get_logger
from app.notifiers.base import (
    BaseNotifier,
    NotificationResult,
    parse_retry_after_seconds,
    register_notifier,
)
from app.schemas.lead import HotLeadPayload

logger = get_logger(__name__)

_TELEGRAM_MAX_MESSAGE_LEN = 4096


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
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
        )

    @staticmethod
    def format_message(lead: HotLeadPayload) -> str:
        """Render a safe HTML alert bounded within Telegram's 4096-character limit."""
        score = lead.score if lead.score is not None else "?"
        channel = html.escape(lead.source_channel or lead.source)
        title = html.escape(lead.title[:220])
        pain = html.escape((lead.pain_summary or "N/A")[:600])
        budget = html.escape((lead.budget_stage_estimate or "N/A")[:200])
        pitch = html.escape(lead.pitch_draft[:1400]) if lead.pitch_draft else ""
        url = html.escape(lead.url)

        pitch_section = f"\n\n<b>Draft Pitch:</b>\n<pre>{pitch}</pre>" if pitch else ""
        message = (
            f"<b>Hot Robomate Lead (Score: {score}/10)</b>\n"
            f"<b>Source:</b> {html.escape(lead.source)} | {channel}\n"
            f"<b>Title:</b> {title}\n\n"
            f"<b>Pain / Need:</b> {pain}\n"
            f"<b>Budget / Stage:</b> {budget}"
            f"{pitch_section}\n\n"
            f'<a href="{url}">Open Original Post</a>'
        )
        if len(message) > _TELEGRAM_MAX_MESSAGE_LEN:
            return message[: _TELEGRAM_MAX_MESSAGE_LEN - 3] + "..."
        return message

    def _retry_wait(self, retry_state: RetryCallState) -> float:
        """Honor Telegram Retry-After on 429; otherwise use exponential backoff."""
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
            retry_after = parse_retry_after_seconds(exc.response)
            if retry_after is not None:
                return min(retry_after, self._max_retry_after_seconds)
        return wait_exponential(
            multiplier=1,
            min=self._retry_min_wait,
            max=self._retry_max_wait,
        )(retry_state)

    async def send(self, client: httpx.AsyncClient, lead: HotLeadPayload) -> NotificationResult:
        """Deliver a single hot lead alert to Telegram."""
        endpoint = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": self.format_message(lead),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._max_attempts),
                wait=self._retry_wait,
                retry=retry_if_exception(is_retryable_http_error),
                reraise=True,
            ):
                with attempt:
                    response = await client.post(endpoint, json=payload)
                    response.raise_for_status()
                    data = response.json()
                    message_id = (
                        data.get("result", {}).get("message_id") if isinstance(data, dict) else None
                    )
                    return NotificationResult(
                        channel=self.channel_name,
                        success=True,
                        external_record_id=str(message_id) if message_id is not None else None,
                    )
        except httpx.HTTPError as exc:
            logger.warning("Telegram delivery failed for lead %s: %s", lead.id, exc)
            return NotificationResult(
                channel=self.channel_name,
                success=False,
                error_message=str(exc)[:500],
            )

        return NotificationResult(
            channel=self.channel_name,
            success=False,
            error_message="Unexpected Telegram retry termination.",
        )


register_notifier("telegram", TelegramNotifier.from_settings)
