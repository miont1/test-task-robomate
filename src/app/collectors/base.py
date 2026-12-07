"""Base collector contract, normalized post DTO, HTML cleaner, and registry."""

from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel, Field, field_validator

from app.core.config import Settings

_TAG_BREAK_RE = re.compile(r"(?:<br\s*/?>|</?(?:p|div|li|h[1-6])>)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def clean_html_text(raw: str | None) -> str:
    """Convert API HTML fragments (HN or RemoteOK descriptions) into clean plain text."""
    if not raw:
        return ""
    with_breaks = _TAG_BREAK_RE.sub("\n", raw)
    stripped = _HTML_TAG_RE.sub("", with_breaks)
    unescaped = html.unescape(stripped)
    lines = [line.strip() for line in unescaped.splitlines()]
    normalized = "\n".join(lines).strip()
    return _MULTI_NEWLINE_RE.sub("\n\n", normalized)


class RawPost(BaseModel):
    """Normalized post payload returned by every ingestion collector."""

    source: str
    source_channel: str | None = None
    external_id: str
    url: str
    author: str | None = None
    title: str
    body: str = ""
    published_at: datetime
    raw_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("published_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        """Normalize naive or offset datetimes into timezone-aware UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @property
    def full_text(self) -> str:
        """Combined title and body text for filtering and LLM qualification."""
        return f"{self.title}\n\n{self.body}".strip()


class BaseCollector(ABC):
    """Abstract base class for pluggable B2B lead ingestion sources."""

    source_name: ClassVar[str]

    @abstractmethod
    async def fetch_posts(
        self,
        client: httpx.AsyncClient,
        *,
        since: datetime,
    ) -> list[RawPost]:
        """Fetch and normalize posts published at or after ``since`` (UTC)."""


CollectorFactory = Callable[[Settings], BaseCollector]
_COLLECTOR_REGISTRY: dict[str, CollectorFactory] = {}


def register_collector(name: str, factory: CollectorFactory) -> None:
    """Register a collector factory by lowercase source name."""
    normalized = name.strip().lower()
    if not normalized:
        raise ValueError("Collector name must not be empty.")
    _COLLECTOR_REGISTRY[normalized] = factory


def list_registered_collectors() -> list[str]:
    """Return sorted names of all registered collectors."""
    return sorted(_COLLECTOR_REGISTRY.keys())


def build_collectors(settings: Settings) -> list[BaseCollector]:
    """Instantiate all collectors enabled in runtime settings."""
    collectors: list[BaseCollector] = []
    for name in settings.enabled_collectors:
        normalized = name.strip().lower()
        factory = _COLLECTOR_REGISTRY.get(normalized)
        if factory is None:
            available = ", ".join(list_registered_collectors()) or "none"
            raise ValueError(f"Unknown collector '{name}'. Registered collectors: {available}.")
        collectors.append(factory(settings))
    return collectors


def is_retryable_http_error(exc: BaseException) -> bool:
    """Return True for transient network errors, timeouts, 429, or 5xx responses."""
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        return status_code == 429 or status_code >= 500
    return False
