"""robots.txt: fetched once per origin (scheme + host) and cached.

Status handling follows RFC 9309:
- 2xx: parse the rules;
- 4xx (except 429): "unavailable" -> everything may be crawled;
- 429, 5xx, timeouts, network errors: "unreachable" -> nothing may be crawled now; the site
  is retried later.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from protego import Protego

from prospector.crawler.netguard import PrivateAddressError

ROBOTS_MAX_BYTES = 500 * 1024


class RobotsUnavailableError(Exception):
    """robots.txt could not be fetched (5xx/429/network): crawling is not allowed now.

    ``no_connection``: nothing answers at this address at all (e.g. no HTTPS), so there is
    no server whose rules could be missed; another address of the site may work."""

    def __init__(self, reason: str, *, no_connection: bool = False) -> None:
        super().__init__(reason)
        self.no_connection = no_connection


@dataclass
class RobotsPolicy:
    origin: str
    parser: Protego | None = None
    allow_all: bool = False
    unreachable_reason: str | None = None
    no_connection: bool = False
    sitemaps: list[str] = field(default_factory=list)

    def can_fetch(self, url: str, user_agent: str) -> bool:
        if self.unreachable_reason:
            return False
        if self.allow_all or self.parser is None:
            return True
        return bool(self.parser.can_fetch(url, user_agent))

    def crawl_delay(self, user_agent: str) -> float | None:
        if self.parser is None:
            return None
        delay = self.parser.crawl_delay(user_agent)
        return float(delay) if delay is not None else None


# fetch_raw(url) -> (status_code, body_text); raises on network failure
RawFetch = Callable[[str], Awaitable[tuple[int, str]]]


def robots_url_for(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/robots.txt"


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


class RobotsCache:
    def __init__(
        self,
        fetch_raw: RawFetch,
        *,
        ttl_seconds: float = 24 * 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch_raw = fetch_raw
        self._ttl = ttl_seconds
        self._clock = clock
        self._cache: dict[str, tuple[float, RobotsPolicy]] = {}

    async def policy_for(self, url: str) -> RobotsPolicy:
        key = origin_of(url)
        cached = self._cache.get(key)
        if cached and self._clock() - cached[0] < self._ttl:
            return cached[1]
        policy = await self._load(key)
        self._cache[key] = (self._clock(), policy)
        return policy

    async def _load(self, origin: str) -> RobotsPolicy:
        try:
            status, body = await self._fetch_raw(origin + "/robots.txt")
        except PrivateAddressError:
            raise  # not a temporary problem: the caller must not retry
        except Exception as exc:  # network error = unreachable
            reason = f"robots.txt unreachable ({type(exc).__name__}: {exc})"
            refused = isinstance(exc, httpx.ConnectError)
            return RobotsPolicy(origin, unreachable_reason=reason, no_connection=refused)
        if 200 <= status < 300:
            parser = Protego.parse(body[:ROBOTS_MAX_BYTES])
            return RobotsPolicy(origin, parser=parser, sitemaps=list(parser.sitemaps))
        if status == 429 or status >= 500:
            return RobotsPolicy(origin, unreachable_reason=f"robots.txt returned HTTP {status}")
        return RobotsPolicy(origin, allow_all=True)  # 4xx: no robots.txt
