"""Base notifier contract, retry helpers, and active channel registry."""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, ClassVar

import httpx

from app.core.config import Settings
from app.core.http import parse_retry_after_seconds
from app.schemas.lead import HotLeadPayload, NotificationResult

if TYPE_CHECKING:
    from app.core.rate_limit import AirtableRateLimiter


class BaseNotifier(ABC):
    """Abstract base class for pluggable hot-lead notification channels."""

    channel_name: ClassVar[str]

    @abstractmethod
    async def send(self, client: httpx.AsyncClient, lead: HotLeadPayload) -> NotificationResult:
        """Deliver a hot lead to the external channel and return a NotificationResult."""

    async def send_batch(
        self,
        client: httpx.AsyncClient,
        leads: Sequence[HotLeadPayload],
    ) -> list[NotificationResult]:
        """Deliver multiple hot leads sequentially by default; channels may override."""
        return [await self.send(client, lead) for lead in leads]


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


def build_active_notifiers(
    settings: Settings,
    *,
    airtable_rate_limiter: AirtableRateLimiter | None = None,
) -> list[BaseNotifier]:
    """Instantiate all notifiers whose credentials are configured in settings."""
    notifiers: list[BaseNotifier] = []
    for name in sorted(_NOTIFIER_REGISTRY):
        factory = _NOTIFIER_REGISTRY[name]
        if (
            name == "airtable"
            and airtable_rate_limiter is not None
            and "rate_limiter" in inspect.signature(factory).parameters
        ):
            instance = factory(settings, rate_limiter=airtable_rate_limiter)  # type: ignore[call-arg]
        else:
            instance = factory(settings)
        if instance is not None:
            notifiers.append(instance)
    return notifiers


__all__ = [
    "BaseNotifier",
    "NotificationResult",
    "NotifierFactory",
    "build_active_notifiers",
    "list_registered_notifiers",
    "parse_retry_after_seconds",
    "register_notifier",
]
