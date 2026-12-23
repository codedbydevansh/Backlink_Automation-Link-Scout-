"""Polite HTTP fetcher. GET only.

Every request:
1. checks robots.txt for its origin (also for each redirect hop);
2. waits for the per-domain rate limiter (random 2-5 s, or Crawl-delay);
3. is retried with exponential backoff on timeouts, 429 and 5xx, honouring Retry-After;
4. is logged through ``log`` (-> crawl_log).

Pages are capped per site (``max_pages``), in size (``max_bytes``, counted after unpacking) and
in time. Connections to non-public addresses are refused by the transport (``netguard.py``).
"""

from __future__ import annotations

import asyncio
import time
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Protocol

import httpx
from bs4 import UnicodeDammit
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt

from prospector.crawler.html import safe_urljoin
from prospector.crawler.js_fallback import looks_js_rendered
from prospector.crawler.netguard import PrivateAddressError
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.crawler.robots import (
    ROBOTS_MAX_BYTES,
    RobotsCache,
    RobotsPolicy,
    RobotsUnavailableError,
)
from prospector.domain_utils import is_same_site, try_normalise_domain
from prospector.extractors.guest_signs import GuestSign
from prospector.http_utils import parse_retry_after

ROBOTS_TOKEN = "ProspectorBot"
BOT_VERSION = "1.0"
MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
ROBOTS_RETRIES = 2
SLOWEST = 3  # times the timeout: a page that is not complete by then is given up
BACKOFF_BASE = 2.0  # seconds: retries wait 2, 4, 8...
REDIRECT_CODES = {301, 302, 303, 307, 308}


def build_user_agent(contact_email: str) -> str:
    """``ProspectorBot/1.0 (+contact: you@example.com)``"""
    if not contact_email or "@" not in contact_email:
        raise ValueError("a contact email is required for the crawler User-Agent")
    return f"{ROBOTS_TOKEN}/{BOT_VERSION} (+contact: {contact_email.strip()})"


# ------------------------------------------------------------------- results


@dataclass
class FetchedPage:
    url: str
    final_url: str
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    content: bytes = b""
    elapsed_ms: int = 0
    rendered_js: bool = False
    truncated: bool = False
    offsite_redirect: str | None = None
    listed_as: GuestSign | None = None  # an article found on a list of guest articles

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def is_html(self) -> bool:
        ct = self.content_type
        if ct in ("text/html", "application/xhtml+xml"):
            return True
        return not ct and self.content[:512].lstrip().lower().startswith(
            (b"<!doctype html", b"<html")
        )

    @property
    def is_xml(self) -> bool:
        ct = self.content_type
        return ct.endswith("xml") or self.content[:100].lstrip().startswith(b"<?xml")

    @cached_property
    def text(self) -> str:
        charset = None
        ctype = self.headers.get("content-type", "")
        if "charset=" in ctype:
            charset = ctype.split("charset=", 1)[1].split(";")[0].strip().strip("\"'")
        dammit = UnicodeDammit(self.content, [charset] if charset else [], is_html=self.is_html)
        return dammit.unicode_markup or ""


class RobotsDisallowedError(Exception):
    def __init__(self, url: str, reason: str | None = None) -> None:
        super().__init__(reason or f"robots.txt disallows {url} for {ROBOTS_TOKEN}")
        self.url = url


class PageBudgetExceededError(Exception):
    pass


class FetchError(Exception):
    """No usable response. ``temporary``: network trouble that survived all retries, worth
    trying again later; otherwise (redirect loop, broken response, private address) not."""

    def __init__(self, url: str, reason: str, *, temporary: bool = True) -> None:
        super().__init__(f"{url}: {reason}")
        self.url = url
        self.reason = reason
        self.temporary = temporary


class NonPublicAddressError(FetchError):
    """The site points at a private, loopback or link-local address."""


class _Retryable(Exception):
    def __init__(self, reason: str, retry_after: float | None = None, page=None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after
        self.page = page


class Renderer(Protocol):
    async def render(self, url: str) -> str | None: ...


# log(stage, url, status, http_status, error, duration_ms)
FetchLog = Callable[[str, str, str, int | None, str | None, int | None], None]


def _no_log(*_args) -> None:
    return None


# ------------------------------------------------------------------- fetcher


def _headers_of(resp: httpx.Response) -> dict[str, str]:
    headers = {k.lower(): v for k, v in resp.headers.items()}
    if robots := resp.headers.get_list("x-robots-tag"):
        headers["x-robots-tag"] = "\n".join(robots)  # each line may be for another crawler
    return headers


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        user_agent: str,
        limiter: DomainRateLimiter,
        max_retries: int = 3,
        max_pages: int = 25,
        timeout: float = 20,
        max_bytes: int = MAX_BYTES,
        max_crawl_delay: float | None = None,
        renderer: Renderer | None = None,
        on_page: Callable[[str, FetchedPage], None] | None = None,
        before_page: Callable[[], None] | None = None,
        log: FetchLog = _no_log,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        backoff_base: float | None = None,
        max_backoff: float = 120.0,
    ) -> None:
        self.client = client
        self.user_agent = user_agent
        self.limiter = limiter
        self.max_retries = max_retries
        self.max_pages = max_pages
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_crawl_delay = max_crawl_delay
        self.renderer = renderer
        self.on_page = on_page
        self.before_page = before_page  # raises to stop the crawl between two pages
        self.log = log
        self._sleep = sleep
        self.backoff_base = BACKOFF_BASE if backoff_base is None else backoff_base
        self.max_backoff = max_backoff
        self.pages_fetched = 0
        self.robots = RobotsCache(self._fetch_robots)

    # ------------------------------------------------------------- robots

    async def _fetch_robots(self, url: str) -> tuple[int, str]:
        """robots.txt with the same retries as a page. Without them one short network
        failure would cost the whole site, or its https:// version."""
        for attempt in range(1, min(self.max_retries, ROBOTS_RETRIES) + 1):
            try:
                status, body = await self._fetch_robots_once(url)
            except (httpx.HTTPError, TimeoutError):
                pass
            else:
                if status != 429 and status < 500:
                    return status, body
            await self._sleep(min(self.backoff_base**attempt, self.max_backoff))
        return await self._fetch_robots_once(url)

    async def _fetch_robots_once(self, url: str) -> tuple[int, str]:
        """Follows redirects itself, so that every hop waits its turn and is logged."""
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            await self.limiter.wait(self._key(current))
            started = time.monotonic()  # after the wait: the log shows when we really asked
            try:
                async with (
                    asyncio.timeout(self.timeout * SLOWEST),
                    self.client.stream(
                        "GET",
                        current,
                        headers=self._headers(),
                        timeout=self.timeout,
                        follow_redirects=False,
                    ) as resp,
                ):
                    body = await self._read(resp, ROBOTS_MAX_BYTES)
            except (httpx.HTTPError, PrivateAddressError, TimeoutError) as exc:
                reason = f"{type(exc).__name__}: {exc}"[:300]
                self.log("robots", current, "error", None, reason, self._ms(started))
                raise
            status = "ok" if resp.status_code < 400 else "http_error"
            self.log("robots", current, status, resp.status_code, None, self._ms(started))
            location = resp.headers.get("location")
            if resp.status_code not in REDIRECT_CODES or not location:
                return resp.status_code, body.decode("utf-8", errors="replace")
            current = safe_urljoin(current, location)
            if not current.startswith(("http://", "https://")):
                break
        # a loop or a dead end: like a missing robots.txt (RFC 9309, 2.3.1.2)
        return 404, ""

    @staticmethod
    async def _read(resp: httpx.Response, limit: int) -> bytes:
        """At most ``limit`` bytes after unpacking; the rest is never downloaded.

        Unpacked here and not by httpx, which unpacks each piece completely before it can be
        measured, and as often as the header says: 2 KB can become gigabytes."""
        if resp.is_stream_consumed:  # a mocked response is complete from the start
            return resp.content[:limit]
        header = resp.headers.get("content-encoding", "").lower()
        codings = [c for c in (part.strip() for part in header.split(",")) if c != "identity"]
        codings = [c for c in codings if c]
        if len(codings) > 1 or (codings and codings[0] not in ("gzip", "x-gzip", "deflate")):
            raise httpx.DecodingError(f"refused content-encoding: {header[:60]}")
        unpacker = zlib.decompressobj(47) if codings else None  # 47: gzip or zlib header
        body = bytearray()
        async for chunk in resp.aiter_raw():
            if unpacker is None:
                body += chunk[: limit - len(body)]
            else:
                try:
                    while chunk and len(body) < limit:
                        body += unpacker.decompress(chunk, limit - len(body))
                        chunk = unpacker.unconsumed_tail
                except zlib.error as exc:
                    raise httpx.DecodingError(f"broken compression: {exc}") from None
            if len(body) >= limit:
                break
        return bytes(body)

    async def robots_policy(self, url: str) -> RobotsPolicy:
        """The host's rules; its Crawl-delay applies from the very next request."""
        policy = await self.robots.policy_for(url)
        self.limiter.set_crawl_delay(self._key(url), policy.crawl_delay(self.user_agent))
        return policy

    # -------------------------------------------------------------- fetch

    async def fetch(self, url: str, stage: str, *, render_js: bool = True) -> FetchedPage:
        """GET ``url`` politely. Raises RobotsDisallowedError, RobotsUnavailableError,
        PageBudgetExceededError or FetchError. HTTP error statuses are returned, not raised."""
        if not url.startswith(("http://", "https://")):  # e.g. an empty <loc> in a sitemap
            raise FetchError(url, "not a web address", temporary=False)
        current = url
        page: FetchedPage | None = None
        for _hop in range(MAX_REDIRECTS + 1):
            if self.before_page is not None:
                self.before_page()
            await self._check_robots(current, stage)
            if self.pages_fetched >= self.max_pages:
                self.log(stage, current, "skipped", None, "page budget exhausted", None)
                raise PageBudgetExceededError(f"max {self.max_pages} pages per site")
            self.pages_fetched += 1
            page = await self._get_with_retries(current, stage)
            location = page.headers.get("location")
            if page.status in REDIRECT_CODES and location:
                target = safe_urljoin(current, location)
                if not target:
                    raise FetchError(url, "redirect to a malformed URL", temporary=False)
                if not is_same_site(target, url):
                    self.log(stage, current, "redirect_offsite", page.status, target, None)
                    return replace(page, url=url, final_url=current, offsite_redirect=target)
                current = target
                continue
            break
        else:
            raise FetchError(url, f"more than {MAX_REDIRECTS} redirects", temporary=False)

        assert page is not None
        page = replace(page, url=url)
        if (
            render_js
            and self.renderer
            and page.ok
            and page.is_html
            and looks_js_rendered(page.text)
        ):
            page = await self._render(page, stage)
        if self.on_page is not None:
            self.on_page(stage, page)
        return page

    async def _check_robots(self, url: str, stage: str) -> None:
        try:
            policy = await self.robots_policy(url)
        except PrivateAddressError as exc:
            raise NonPublicAddressError(url, str(exc), temporary=False) from None
        except ValueError as exc:  # not a usable URL, e.g. "https://[bad/"
            raise FetchError(url, f"invalid URL ({exc})", temporary=False) from None
        if policy.unreachable_reason:
            self.log(stage, url, "robots_unreachable", None, policy.unreachable_reason, None)
            raise RobotsUnavailableError(
                policy.unreachable_reason, no_connection=policy.no_connection
            )
        if not policy.can_fetch(url, self.user_agent):
            self.log(stage, url, "robots_disallowed", None, None, None)
            raise RobotsDisallowedError(url)
        delay = policy.crawl_delay(self.user_agent)
        if delay and self.max_crawl_delay is not None and delay > self.max_crawl_delay:
            reason = f"robots.txt Crawl-delay {delay:g}s is too long"
            self.log(stage, url, "robots_disallowed", None, reason, None)
            raise RobotsDisallowedError(url, reason)

    async def rendered(self, page: FetchedPage, stage: str) -> FetchedPage:
        """The page as the browser shows it; unchanged if there is no browser."""
        if self.renderer is None or page.rendered_js or not page.is_html:
            return page
        return await self._render(page, stage)

    async def _render(self, page: FetchedPage, stage: str) -> FetchedPage:
        if self.pages_fetched >= self.max_pages:
            return page
        self.pages_fetched += 1
        await self.limiter.wait(self._key(page.final_url))
        started = time.monotonic()
        try:
            html = await self.renderer.render(page.final_url)
        except Exception as exc:  # rendering is best effort
            self.log(
                stage + ":js", page.final_url, "error", None, str(exc)[:500], self._ms(started)
            )
            return page
        if not html:
            return page
        self.log(stage + ":js", page.final_url, "ok", page.status, None, self._ms(started))
        return replace(
            page,
            content=html.encode("utf-8"),
            headers={**page.headers, "content-type": "text/html; charset=utf-8"},
            rendered_js=True,
        )

    # ------------------------------------------------------------ helpers

    async def _get_with_retries(self, url: str, stage: str) -> FetchedPage:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self.max_retries + 1),
            wait=self._wait,
            retry=retry_if_exception_type(_Retryable),
            sleep=self._sleep,
            reraise=True,
        )
        try:
            async for attempt in retrying:
                with attempt:
                    return await self._get_once(url, stage)
        except _Retryable as exc:
            if exc.page is not None:
                return exc.page  # persistent 429/5xx: hand the response to the caller
            raise FetchError(url, str(exc)) from None
        raise AssertionError("unreachable")  # pragma: no cover

    def _wait(self, retry_state) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, _Retryable) and exc.retry_after is not None:
            return min(exc.retry_after, self.max_backoff)
        return min(self.backoff_base**retry_state.attempt_number, self.max_backoff)

    async def _get_once(self, url: str, stage: str) -> FetchedPage:
        await self.limiter.wait(self._key(url))
        started = time.monotonic()
        try:
            async with (
                asyncio.timeout(self.timeout * SLOWEST),
                self.client.stream(
                    "GET",
                    url,
                    headers=self._headers(),
                    timeout=self.timeout,
                    follow_redirects=False,
                ) as resp,
            ):
                body = await self._read(resp, self.max_bytes + 1)
                truncated = len(body) > self.max_bytes
                page = FetchedPage(
                    url=url,
                    final_url=url,
                    status=resp.status_code,
                    headers=_headers_of(resp),
                    content=body[: self.max_bytes],
                    elapsed_ms=self._ms(started),
                    truncated=truncated,
                )
        except httpx.TimeoutException:
            self.log(stage, url, "error", None, "timeout", self._ms(started))
            raise _Retryable("timeout") from None
        except TimeoutError:  # answers, but a few bytes at a time
            self.log(stage, url, "error", None, "too slow", self._ms(started))
            raise _Retryable("too slow") from None
        except httpx.TransportError as exc:
            self.log(stage, url, "error", None, type(exc).__name__, self._ms(started))
            raise _Retryable(f"network error ({type(exc).__name__})") from None
        except PrivateAddressError as exc:
            self.log(stage, url, "refused", None, str(exc), self._ms(started))
            raise NonPublicAddressError(url, str(exc), temporary=False) from None
        except (httpx.HTTPError, httpx.InvalidURL) as exc:  # e.g. undecodable compression
            self.log(stage, url, "error", None, type(exc).__name__, self._ms(started))
            raise FetchError(url, f"bad response ({type(exc).__name__})", temporary=False) from None

        status = "ok" if page.status < 400 else "http_error"
        self.log(stage, url, status, page.status, None, page.elapsed_ms)
        if page.status == 429 or page.status >= 500:
            raise _Retryable(
                f"HTTP {page.status}", parse_retry_after(page.headers.get("retry-after")), page
            )
        return page

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.5",
            "Accept-Language": "en;q=0.9,*;q=0.5",
            "Accept-Encoding": "gzip, deflate",  # what _read unpacks
        }

    @staticmethod
    def _key(url: str) -> str:
        return try_normalise_domain(url) or url

    @staticmethod
    def _ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)
