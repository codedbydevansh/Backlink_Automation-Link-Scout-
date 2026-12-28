"""DataForSEO (https://dataforseo.com) Google organic results, "live" method.

How it differs from a page-by-page API:

- There is no page parameter. One request asks for ``pages`` pages at once (``depth``), and
  each page of 10 results is billed, so it counts as that many searches.
- Search operators (``intitle:``, ``inurl:``, ...) multiply the price by 5 each. Discovery
  therefore uses only the plain phrase queries by default (``search.variants``).
- Google serves some automated requests "poisoned" pages full of unrelated sites.
  ``resolve_poisoned_results`` repairs them for the price of one more page; it stays on,
  because crawling unrelated sites costs far more.

- Google wraps result links as ``google.com/goto?url=<opaque>``. ``resolve_goto_urls`` makes
  DataForSEO return the real addresses (up to 40 s slower); without it no result is usable.

The task is submitted with HTTP POST, the only method this API accepts. It goes to
``API_BASE``, never to a crawled site. See ALLOWED_WRITE_CALLS in test_compliance.py.

Credentials travel in the Authorization header and are never part of a message or a log.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt

from prospector.discovery.providers.base import (
    AuthError,
    NoAnswerError,
    QuotaExceededError,
    RateLimitedError,
    SearchPage,
    SearchProvider,
    SearchProviderError,
    SearchResult,
)

log = structlog.get_logger(__name__)

API_BASE = "https://api.dataforseo.com/v3"
RESULTS_PER_PAGE = 10

# USD, live method, from the pricing page on 2026-12-22. Only for estimates and for turning
# the balance into a number of searches; the response says what was really charged.
FIRST_PAGE_PRICE = 0.004  # includes the poisoned-results check
NEXT_PAGE_PRICE = 0.002
OPERATOR_FACTOR = 5
_OPERATOR = re.compile(
    r"\b(allinanchor|allintext|allintitle|allinurl|cache|define|filetype|id|inanchor|info|"
    r"intext|intitle|inurl|link|site):",
    re.I,
)

# a wrapped link that was not resolved: it does not say which site it leads to
_GOOGLE_LINK = re.compile(r"https?://(www\.)?google\.[a-z.]+/(goto|url)\?", re.I)

# https://docs.dataforseo.com/v3/appendix/errors/
OK = 20000
PARTIAL = 40106  # some pages missing, and not charged
NO_RESULTS = 40102
BAD_LOGIN = {40100, 40104, 40207}  # wrong login, account not verified, IP not allowed
NO_MONEY = {40200, 40201, 40203, 40210}  # balance, paused account, own cost limit
RATE_LIMITED = {40202, 40209}
TEMPORARY = {40101, 40103}  # plus every 5xxxx


@dataclass(frozen=True)
class Numbers:
    """One kind of number about many sites at once (up to 1,000)."""

    path: str
    fields: dict[str, tuple[str, ...]]  # our name -> where it stands in an item of the answer
    per_request: float  # USD, from the pricing pages on 2026-12-28
    per_site: float
    options: dict[str, Any] = field(default_factory=dict)


_LINKS = (0.024, 0.000036)
NUMBERS: dict[str, Numbers] = {
    # no location: visits from Google in all countries together
    "traffic": Numbers(
        "/dataforseo_labs/google/bulk_traffic_estimation/live",
        {
            "traffic": ("metrics", "organic", "etv"),
            "keywords": ("metrics", "organic", "count"),
        },
        0.012,
        0.00012,
        {"item_types": ["organic"]},
    ),
    "link rank": Numbers(
        "/backlinks/bulk_ranks/live", {"link_rank": ("rank",)}, *_LINKS,
        {"rank_scale": "one_hundred"},
    ),
    "linking sites": Numbers(
        "/backlinks/bulk_referring_domains/live",
        {"linking_sites": ("referring_main_domains",)},
        *_LINKS,
    ),
    "backlinks": Numbers(
        "/backlinks/bulk_backlinks/live", {"backlinks": ("backlinks",)}, *_LINKS
    ),
    "spam score": Numbers(
        "/backlinks/bulk_spam_score/live", {"spam_score": ("spam_score",)}, *_LINKS
    ),
}  # fmt: skip


def numbers_price(what: str, sites: int) -> float:
    return NUMBERS[what].per_request + NUMBERS[what].per_site * sites


def estimate_cost(query: str, pages: int) -> float:
    """Most this query can cost, in USD."""
    price = FIRST_PAGE_PRICE + NEXT_PAGE_PRICE * (pages - 1)
    return price * OPERATOR_FACTOR ** len(_OPERATOR.findall(query))


class _Retryable(Exception):
    def __init__(self, message: str, *, rate_limited: bool = False) -> None:
        super().__init__(message)
        self.rate_limited = rate_limited


class DataForSeoProvider(SearchProvider):
    name = "dataforseo"

    def __init__(
        self,
        login: str,
        password: str,
        *,
        pages: int = 1,
        location_code: int = 2840,
        language_code: str = "en",
        timeout: float = 300,  # usually seconds; the API documents a maximum of 260 s
        max_retries: int = 3,
        base_url: str = API_BASE,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not login or not password:
            raise ValueError("DataForSEO login or password is empty")
        self._auth = httpx.BasicAuth(login, password)
        self.pages_per_request = pages
        self.location_code = location_code
        self.language_code = language_code
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_url = base_url
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient()
        self._sleep = sleep

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ public

    async def search(self, query: str, page: int = 1) -> SearchPage:
        """All ``pages_per_request`` pages of ``query`` in one request."""
        if page != 1:
            raise ValueError("DataForSEO returns all pages of a query at once")
        task = {
            "keyword": query.replace("%", "%25").replace("+", "%2B"),  # the API decodes both
            "location_code": self.location_code,
            "language_code": self.language_code,
            "depth": self.pages_per_request * RESULTS_PER_PAGE,
            "resolve_poisoned_results": True,
            "resolve_goto_urls": True,
        }
        data = await self._with_retries(self._post, "/serp/google/organic/live/regular", task)
        return parse_response(data, self.pages_per_request)

    def estimate_cost(self, query: str) -> float:
        return estimate_cost(query, self.pages_per_request)

    async def remaining_searches(self) -> int | None:
        """The balance as a number of plain searches, rounded down. The account endpoint is
        free. Its response holds account details: only the number leaves this method."""
        if not self.has_login:
            return None
        data = await self._with_retries(self._get_account)
        try:
            balance = float(data["tasks"][0]["result"][0]["money"]["balance"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
        return max(0, int(balance / FIRST_PAGE_PRICE + 1e-9))

    async def site_numbers(
        self, what: str, domains: Sequence[str]
    ) -> tuple[dict[str, dict[str, int | None]], float]:
        """One entry of ``NUMBERS`` for these sites, and what it cost. A site that the answer
        leaves out is left out here too."""
        kind = NUMBERS[what]
        task = {"targets": list(domains), **kind.options}
        data = await self._with_retries(self._post, kind.path, task)
        task = (data.get("tasks") or [{}])[0] or {}
        result = (task.get("result") or [{}])[0] or {}
        out = {
            str(item.get("target")).removeprefix("www."): {
                name: _whole(item, where) for name, where in kind.fields.items()
            }
            for item in result.get("items") or []
        }
        return out, float(data.get("cost") or 0)

    # ----------------------------------------------------------------- helpers

    async def _with_retries(self, call, *args) -> dict[str, Any]:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self.max_retries + 1),
            wait=lambda state: min(2.0**state.attempt_number, 60.0),
            retry=retry_if_exception_type(_Retryable),
            sleep=self._sleep,
            reraise=True,
        )
        try:
            async for attempt in retrying:
                with attempt:
                    return _checked(await call(*args))
        except _Retryable as exc:
            cls = RateLimitedError if exc.rate_limited else SearchProviderError
            raise cls(f"DataForSEO: {exc} (after {self.max_retries + 1} attempts)") from None
        except (httpx.ConnectError, httpx.ConnectTimeout):  # never sent
            raise SearchProviderError("DataForSEO: cannot connect") from None
        except httpx.HTTPError as exc:
            # sent, but no answer: it may have been charged, so it is not sent again
            raise NoAnswerError(f"DataForSEO: no answer ({type(exc).__name__})") from None
        raise AssertionError("unreachable")  # pragma: no cover

    async def _post(self, path: str, task: dict[str, Any]) -> httpx.Response:
        url = f"{self.base_url}{path}"
        return await self._client.post(url, json=[task], auth=self._auth, timeout=self.timeout)

    async def _get_account(self) -> httpx.Response:
        url = f"{self.base_url}/appendix/user_data"
        return await self._client.get(url, auth=self._auth, timeout=self.timeout)


def _whole(item: Any, where: tuple[str, ...]) -> int | None:
    """The number at this place of the answer; None if there is none."""
    for name in where:
        item = item.get(name) if isinstance(item, dict) else None
    if isinstance(item, bool) or not isinstance(item, (int, float)) or item < 0:
        return None
    return round(item)


def _checked(resp: httpx.Response) -> dict[str, Any]:
    """The response body, or the error that its status codes stand for."""
    try:
        data = resp.json()
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    # the request and its (only) task each have a status code of their own
    task = (data.get("tasks") or [{}])[0] or {}
    for part in (data, task):
        code = part.get("status_code")
        if code is not None and code not in (OK, PARTIAL):
            _raise_for(int(code), str(part.get("status_message") or "no details"))
            return {**data, "tasks": []}  # no results
    if resp.status_code != 200 or not data:
        _raise_for(resp.status_code * 100, f"HTTP {resp.status_code}")
    return data


def _raise_for(code: int, message: str) -> None:
    """Returns only for "no search results", which is an answer and not an error."""
    if code == NO_RESULTS:
        return
    if code in BAD_LOGIN:
        raise AuthError(
            f"DataForSEO refused the login ({code}: {message}). "
            "Check DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD (the API password)."
        )
    if code in NO_MONEY:
        raise QuotaExceededError(f"DataForSEO: no searches possible ({code}: {message})")
    if code in RATE_LIMITED or code == 42900:
        raise _Retryable(f"rate limited ({code})", rate_limited=True)
    if code in TEMPORARY or code >= 50000:
        raise _Retryable(f"temporary error ({code}: {message})")
    raise SearchProviderError(f"DataForSEO error {code}: {message}")


def parse_response(data: dict[str, Any], pages: int = 1) -> SearchPage:
    """Organic results of a (live or saved) response that asked for ``pages`` pages."""
    task = (data.get("tasks") or [{}])[0] or {}
    result = (task.get("result") or [{}])[0] or {}
    organic = [
        item
        for item in result.get("items") or []
        if item.get("type") == "organic" and item.get("url")
    ]
    usable = [item for item in organic if not _GOOGLE_LINK.match(item["url"])]
    if len(usable) < len(organic):
        log.warning("search.unresolved_links", dropped=len(organic) - len(usable))
    results = [
        SearchResult(
            url=item["url"],
            title=item.get("title") or "",
            snippet=item.get("description") or "",
            position=item.get("rank_group"),
        )
        for item in usable
    ]
    per_page = Counter(int(item.get("page") or 1) for item in organic)
    returned = max([1, int(result.get("pages_count") or 1), *per_page])
    return SearchPage(
        results=results,
        has_more=bool(organic) and returned >= pages,
        raw=data,
        page_counts=tuple(per_page[n] for n in range(1, returned + 1)),
        cost_usd=float(data.get("cost") or 0),
    )
