"""Concurrency unit tests for AirtableRateLimiter (5 RPS/base and 50 RPS/PAT)."""

from __future__ import annotations

import asyncio
import heapq
from collections import defaultdict
from typing import Any

from app.core.rate_limit import AirtableRateLimiter


class _VirtualClock:
    """Deterministic virtual event-loop clock for sub-millisecond rate-limiter tests."""

    def __init__(self) -> None:
        self.now: float = 0.0
        self._seq: int = 0
        self._waiters: list[tuple[float, int, asyncio.Future[None]]] = []

    def time(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        if delay <= 0:
            await asyncio.sleep(0)
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        self._seq += 1
        heapq.heappush(self._waiters, (self.now + delay, self._seq, fut))
        await fut

    async def run_until_done(self, task: asyncio.Task[Any]) -> Any:
        while not task.done():
            await asyncio.sleep(0)
            if task.done():
                break
            if self._waiters:
                wake_at, _seq, fut = heapq.heappop(self._waiters)
                if wake_at > self.now:
                    self.now = wake_at
                if not fut.done():
                    fut.set_result(None)
        return await task


def _max_in_rolling_window(timestamps: list[float], width: float = 0.999999) -> int:
    """Compute maximum count of timestamps falling inside any window of width < 1s."""
    ordered = sorted(timestamps)
    left = 0
    best = 0
    for right, ts in enumerate(ordered):
        while ts - ordered[left] > width:
            left += 1
        best = max(best, right - left + 1)
    return best


async def test_enforces_5_rps_per_base_under_concurrency() -> None:
    clock = _VirtualClock()
    limiter = AirtableRateLimiter(
        base_rps=5.0,
        pat_rps=50.0,
        window_seconds=1.0,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    acquired_at: list[float] = []

    async def worker() -> None:
        await limiter.acquire(api_key="pat_alpha", base_id="appBase1")
        acquired_at.append(clock.time())

    async def run_all() -> list[None]:
        return await asyncio.gather(*(worker() for _ in range(12)))

    task = asyncio.create_task(run_all())
    await clock.run_until_done(task)

    assert len(acquired_at) == 12
    assert _max_in_rolling_window(acquired_at) <= 5
    assert clock.time() >= 2.0


async def test_enforces_50_rps_per_pat_across_multiple_bases() -> None:
    clock = _VirtualClock()
    limiter = AirtableRateLimiter(
        base_rps=5.0,
        pat_rps=50.0,
        window_seconds=1.0,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    all_timestamps: list[float] = []
    per_base_timestamps: dict[str, list[float]] = defaultdict(list)

    async def worker(base_id: str) -> None:
        await limiter.acquire(api_key="pat_shared", base_id=base_id)
        ts = clock.time()
        all_timestamps.append(ts)
        per_base_timestamps[base_id].append(ts)

    # 15 bases * 4 requests each = 60 requests; per-base cap (5) is never exceeded,
    # so the shared 50 RPS PAT limit must throttle the final 10 requests into second 2.
    async def run_all() -> list[None]:
        return await asyncio.gather(*(worker(f"appBase{i % 15}") for i in range(60)))

    task = asyncio.create_task(run_all())
    await clock.run_until_done(task)

    assert len(all_timestamps) == 60
    assert _max_in_rolling_window(all_timestamps) <= 50
    for base_ts in per_base_timestamps.values():
        assert _max_in_rolling_window(base_ts) <= 5
    assert clock.time() >= 1.0


async def test_separate_pats_do_not_throttle_each_other() -> None:
    clock = _VirtualClock()
    limiter = AirtableRateLimiter(
        base_rps=5.0,
        pat_rps=5.0,
        window_seconds=1.0,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    timestamps_a: list[float] = []
    timestamps_b: list[float] = []

    async def hit(pat: str, base: str, bucket: list[float]) -> None:
        await limiter.acquire(api_key=pat, base_id=base)
        bucket.append(clock.time())

    async def run_all() -> list[None]:
        coros = [hit("pat_one", "app1", timestamps_a) for _ in range(5)] + [
            hit("pat_two", "app2", timestamps_b) for _ in range(5)
        ]
        return await asyncio.gather(*coros)

    task = asyncio.create_task(run_all())
    await clock.run_until_done(task)

    assert len(timestamps_a) == 5
    assert len(timestamps_b) == 5
    assert clock.time() == 0.0
