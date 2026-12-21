"""Polite per-domain pacing: a random 2-5 s gap (config) between requests to one site.

A robots.txt ``Crawl-delay`` longer than the random gap wins.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable


class DomainRateLimiter:
    def __init__(
        self,
        min_delay: float,
        max_delay: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        if max_delay < min_delay:
            raise ValueError("max_delay must be >= min_delay")
        self.min_delay = min_delay
        self.max_delay = max_delay
        self._clock = clock
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._last: dict[str, float] = {}
        self._crawl_delay: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def set_crawl_delay(self, domain: str, seconds: float | None) -> None:
        if seconds:
            self._crawl_delay[domain] = float(seconds)

    async def wait(self, domain: str) -> float:
        """Sleep as needed before the next request to ``domain``; returns seconds slept."""
        lock = self._locks.setdefault(domain, asyncio.Lock())
        async with lock:
            slept = 0.0
            last = self._last.get(domain)
            if last is not None:
                gap = max(
                    self._rng.uniform(self.min_delay, self.max_delay),
                    self._crawl_delay.get(domain, 0.0),
                )
                remaining = last + gap - self._clock()
                if remaining > 0:
                    await self._sleep(remaining)
                    slept = remaining
            self._last[domain] = self._clock()
            return slept
