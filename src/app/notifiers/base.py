"""Base notifier contract, retry helpers, and active channel registry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import ClassVar

import httpx
from pydantic import BaseModel

from app.core.config import Settings
from app.schemas.lead import HotLeadPayload


class NotificationResult(BaseModel):
    """Outcome of delivering a hot lead to a single external channel."""

    channel: str
    success: bool
    external_record_id: str | None = None
    error_message: str | None = None


class BaseNotifier(ABC):
    """Abstract base class for pluggable hot-lead notification channels."""

    channel_name: ClassVar[str]

    @abstractmethod
    async def send(self, client: httpx.AsyncClient, lead: HotLeadPayload) -> NotificationResult:
        """Deliver a hot lead to the external channel and return a NotificationResult."""


NotifierFactory = Callable[[Settings], BaseNotifier | None]
_NOTIFIER_REGISTRY: dict[str, NotifierFactory] = {}


def register_notifier(name: str, factory: NotifierFactory) -> None:
    """Register a notifier factory by lowercase channel name."""
    normalized = name.strip().lower()
    if not normalized:
        raise ValueError("Notifier name must not be empty.")
    _NOTIFIER_REGISTRY[normalized] = factory


def list_registered_notifiers() -> list[str]:
    """Return sorted names of all registered notification channels."""
    return sorted(_NOTIFIER_REGISTRY.keys())


def build_active_notifiers(settings: Settings) -> list[BaseNotifier]:
    """Instantiate all notifiers whose credentials are configured in settings."""
    notifiers: list[BaseNotifier] = []
    for name in sorted(_NOTIFIER_REGISTRY):
        instance = _NOTIFIER_REGISTRY[name](settings)
        if instance is not None:
            notifiers.append(instance)
    return notifiers


def parse_retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse a numeric Retry-After header value in seconds when present."""
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        delay = float(raw.strip())
    except ValueError:
        return None
    return max(0.0, delay)
