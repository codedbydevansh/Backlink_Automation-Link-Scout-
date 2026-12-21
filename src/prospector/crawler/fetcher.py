"""Polite HTTP fetcher. GET only.

Every request:
1. checks robots.txt for its origin (also for each redirect hop);
2. waits for the per-domain rate limiter (random 2-5 s, or Crawl-delay);
3. is retried with exponential backoff on timeouts, 429 and 5xx, honouring Retry-After;
4. is logged through ``log`` (-> crawl_log).

Pages are capped per site (``max_pages``) and in size (``max_bytes``).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Protocol
from urllib.parse import urljoin

import httpx
from bs4 import UnicodeDammit
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt

from prospector.crawler.js_fallback import looks_js_rendered
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.crawler.robots import RobotsCache, RobotsPolicy, RobotsUnavailableError
from prospector.domain_utils import is_same_site, try_normalise_domain
from prospector.http_utils import parse_retry_after

ROBOTS_TOKEN = "ProspectorBot"
BOT_VERSION = "1.0"
MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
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
    def __init__(self, url: str) -> None:
        super().__init__(f"robots.txt disallows {url} for {ROBOTS_TOKEN}")
        self.url = url


class PageBudgetExceededError(Exception):
    pass


class FetchError(Exception):
    """Network failure that survived all retries."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{url}: {reason}")
        self.url = url
        self.reason = reason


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
        renderer: Renderer | None = None,
        log: FetchLog = _no_log,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        backoff_base: float = 2.0,
        max_backoff: float = 120.0,
    ) -> None:
        self.client = client
        self.user_agent = user_agent
        self.limiter = limiter
        self.max_retries = max_retries
        self.max_pages = max_pages
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.renderer = renderer
        self.log = log
        self._sleep = sleep
        self.backoff_base = backoff_base
        self.max_backoff = max_backoff
        self.pages_fetched = 0
        self.robots = RobotsCache(self._fetch_robots)

    # ------------------------------------------------------------- robots

    async def _fetch_robots(self, url: str) -> tuple[int, str]:
        started = time.monotonic()
        await self.limiter.wait(self._key(url))
        try:
            resp = await self.client.get(
                url, headers=self._headers(), timeout=self.timeout, follow_redirects=True
            )
        except httpx.HTTPError as exc:
            self.log("robots", url, "error", None, type(exc).__name__, self._ms(started))
            raise
        status = "ok" if resp.status_code < 400 else "http_error"
        self.log("robots", url, status, resp.status_code, None, self._ms(started))
        return resp.status_code, resp.text

    async def robots_policy(self, url: str) -> RobotsPolicy:
        return await self.robots.policy_for(url)

    # -------------------------------------------------------------- fetch

    async def fetch(self, url: str, stage: str, *, render_js: bool = True) -> FetchedPage:
        """GET ``url`` politely. Raises RobotsDisallowedError, RobotsUnavailableError,
        PageBudgetExceededError or FetchError. HTTP error statuses are returned, not raised."""
        current = url
        page: FetchedPage | None = None
        for _hop in range(MAX_REDIRECTS + 1):
            await self._check_robots(current, stage)
            if self.pages_fetched >= self.max_pages:
                self.log(stage, current, "skipped", None, "page budget exhausted", None)
                raise PageBudgetExceededError(f"max {self.max_pages} pages per site")
            self.pages_fetched += 1
            page = await self._get_with_retries(current, stage)
            location = page.headers.get("location")
            if page.status in REDIRECT_CODES and location:
                target = urljoin(current, location)
                if not is_same_site(target, url):
                    self.log(stage, current, "redirect_offsite", page.status, target, None)
                    return replace(page, url=url, final_url=current, offsite_redirect=target)
                current = target
                continue
            break
        else:
            raise FetchError(url, f"more than {MAX_REDIRECTS} redirects")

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
        return page

    async def _check_robots(self, url: str, stage: str) -> None:
        policy = await self.robots.policy_for(url)
        if policy.unreachable_reason:
            self.log(stage, url, "robots_unreachable", None, policy.unreachable_reason, None)
            raise RobotsUnavailableError(policy.unreachable_reason)
        if not policy.can_fetch(url, self.user_agent):
            self.log(stage, url, "robots_disallowed", None, None, None)
            raise RobotsDisallowedError(url)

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
            async with self.client.stream(
                "GET", url, headers=self._headers(), timeout=self.timeout, follow_redirects=False
            ) as resp:
                body = bytearray()
                truncated = False
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self.max_bytes:
                        truncated = True
                        del body[self.max_bytes :]
                        break
                page = FetchedPage(
                    url=url,
                    final_url=url,
                    status=resp.status_code,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    content=bytes(body),
                    elapsed_ms=self._ms(started),
                    truncated=truncated,
                )
        except httpx.TimeoutException:
            self.log(stage, url, "error", None, "timeout", self._ms(started))
            raise _Retryable("timeout") from None
        except httpx.TransportError as exc:
            self.log(stage, url, "error", None, type(exc).__name__, self._ms(started))
            raise _Retryable(f"network error ({type(exc).__name__})") from None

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
        }

    @staticmethod
    def _key(url: str) -> str:
        return try_normalise_domain(url) or url

    @staticmethod
    def _ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)
