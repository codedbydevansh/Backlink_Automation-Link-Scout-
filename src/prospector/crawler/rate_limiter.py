"""Polite per-domain pacing: a random 2-5 s gap (config) between requests to one site.

A robots.txt ``Crawl-delay`` longer than the random gap wins. The registered domain is the
key, so ``www.`` and other hosts of a site share one gap.

``RedisRateLimiter`` keeps the time of the last request in Redis, so the gap also holds
between worker processes and between two jobs for the same site. ``DomainRateLimiter`` is
the in-process version, for tests and tools without Redis.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable

from redis import Redis

LAST_REQUEST_PREFIX = "prospector:last-request:"
KEY_TTL_SECONDS = 3600
SAFETY_MARGIN = 0.05  # covers jitter between taking the slot and the request leaving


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
        """The longest Crawl-delay of the site's hosts applies to the whole site."""
        if seconds:
            self._crawl_delay[domain] = max(float(seconds), self._crawl_delay.get(domain, 0.0))

    async def wait(self, domain: str) -> float:
        """Sleep as needed before the next request to ``domain``; returns seconds slept."""
        lock = self._locks.setdefault(domain, asyncio.Lock())
        async with lock:
            gap = max(
                self._rng.uniform(self.min_delay, self.max_delay),
                self._crawl_delay.get(domain, 0.0),
            )
            slept = 0.0
            while (remaining := self._take_slot(domain, gap)) > 0:
                await self._sleep(remaining)
                slept += remaining
            return slept

    def _take_slot(self, domain: str, gap: float) -> float:
        """Claim the next request if ``gap`` has passed (returns 0), else seconds to wait."""
        now = self._clock()
        last = self._last.get(domain)
        if last is not None and last + gap - now > 1e-9:
            return last + gap - now
        self._last[domain] = now
        return 0.0


# KEYS[1] last request (microseconds, Redis clock); ARGV[1] gap in microseconds; ARGV[2] ttl
_TAKE_SLOT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000000 + tonumber(t[2])
local last = tonumber(redis.call('GET', KEYS[1]) or '0')
local due = last + tonumber(ARGV[1])
if last > 0 and due > now then return string.format('%.0f', due - now) end
redis.call('SET', KEYS[1], string.format('%.0f', now), 'EX', ARGV[2])
return '0'
"""


class RedisRateLimiter(DomainRateLimiter):
    def __init__(self, conn: Redis, min_delay: float, max_delay: float, **kwargs) -> None:
        super().__init__(min_delay, max_delay, **kwargs)
        self._script = conn.register_script(_TAKE_SLOT)

    def _take_slot(self, domain: str, gap: float) -> float:
        if gap <= 0:
            return 0.0
        micros = int((gap + SAFETY_MARGIN) * 1_000_000)
        waiting = self._script(keys=[LAST_REQUEST_PREFIX + domain], args=[micros, KEY_TTL_SECONDS])
        return int(waiting) / 1_000_000
