"""Async dual-tier rate limiter for Airtable API (per-base and per-PAT limits)."""

from __future__ import annotations

import asyncio
import hashlib
import math
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from typing import Any


def _compute_window_params(rps: float, window_seconds: float) -> tuple[int, float]:
    """Convert an RPS target into an integer slot capacity and effective rolling window."""
    if rps <= 0:
        raise ValueError("RPS limit must be greater than zero.")
    if window_seconds <= 0:
        raise ValueError("Window duration must be greater than zero.")

    raw_capacity = rps * window_seconds
    if raw_capacity >= 1.0:
        return math.floor(raw_capacity), window_seconds
    return 1, 1.0 / rps


class AirtableRateLimiter:
    """Enforce simultaneous 5 RPS/base and 50 RPS/PAT rolling-window limits."""

    def __init__(
        self,
        *,
        base_rps: float = 5.0,
        pat_rps: float = 50.0,
        window_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base_capacity, self._base_window = _compute_window_params(base_rps, window_seconds)
        self._pat_capacity, self._pat_window = _compute_window_params(pat_rps, window_seconds)
        self._clock = clock
        self._sleeper = sleeper
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._base_windows: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._pat_windows: dict[str, deque[float]] = defaultdict(deque)

    def _get_lock(self) -> asyncio.Lock:
        """Return an asyncio.Lock bound to the currently running event loop."""
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    @staticmethod
    def _hash_pat(api_key: str) -> str:
        """Hash Personal Access Tokens so raw secrets are never kept in limiter keys."""
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _prune_window(
        windows: dict[Any, deque[float]],
        key: Any,
        *,
        now: float,
        window_seconds: float,
    ) -> deque[float] | None:
        """Drop expired timestamps and remove empty buckets to bound memory usage."""
        queue = windows.get(key)
        if not queue:
            return None
        cutoff = window_seconds - 1e-9
        while queue and (now - queue[0]) >= cutoff:
            queue.popleft()
        if not queue:
            del windows[key]
            return None
        return queue

    async def acquire(self, *, api_key: str, base_id: str) -> None:
        """Wait until both the per-base and per-PAT rolling windows allow one request."""
        pat_key = self._hash_pat(api_key)
        base_key = (pat_key, base_id.strip())

        while True:
            async with self._get_lock():
                now = self._clock()
                base_q = self._prune_window(
                    self._base_windows,
                    base_key,
                    now=now,
                    window_seconds=self._base_window,
                )
                pat_q = self._prune_window(
                    self._pat_windows,
                    pat_key,
                    now=now,
                    window_seconds=self._pat_window,
                )

                wait_base = (
                    (base_q[0] + self._base_window) - now
                    if base_q is not None and len(base_q) >= self._base_capacity
                    else 0.0
                )
                wait_pat = (
                    (pat_q[0] + self._pat_window) - now
                    if pat_q is not None and len(pat_q) >= self._pat_capacity
                    else 0.0
                )

                wait_time = max(wait_base, wait_pat)
                if wait_time <= 1e-9:
                    self._base_windows[base_key].append(now)
                    self._pat_windows[pat_key].append(now)
                    return

            await self._sleeper(wait_time)
