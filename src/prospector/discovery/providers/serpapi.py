"""SerpAPI (https://serpapi.com) Google organic results.

The API key travels as a query parameter, so error messages are built by hand and never
include the request URL, and httpx's request logging is kept at WARNING.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import httpx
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
from prospector.http_utils import parse_retry_after

SERPAPI_URL = "https://serpapi.com/search.json"
ACCOUNT_URL = "https://serpapi.com/account.json"  # free: does not use up a search
# Google shows about 10 organic results per page and ignores ``num``; SerpApi documents
# ``start`` as 0, 10, 20... Every page is one paid search.
GOOGLE_PAGE_SIZE = 10

# httpx logs full request URLs at INFO, which would include api_key.
logging.getLogger("httpx").setLevel(logging.WARNING)


class _Retryable(Exception):
    def __init__(
        self, message: str, retry_after: float | None = None, *, sent: bool = False
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.sent = sent  # it reached them, so it may have been counted


class SerpApiProvider(SearchProvider):
    name = "serpapi"

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 20,
        max_retries: int = 3,
        backoff_base: float = 2.0,
        max_backoff: float = 60.0,
        engine: str = "google",
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key:
            raise ValueError("SerpAPI key is empty")
        self._key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.max_backoff = max_backoff
        self.engine = engine
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._sleep = sleep

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ public

    async def search(self, query: str, page: int = 1) -> SearchPage:
        if page < 1:
            raise ValueError("page is 1-based")
        params: dict[str, Any] = {
            "engine": self.engine,
            "q": query,
            "start": (page - 1) * GOOGLE_PAGE_SIZE,
            "api_key": self._key,
        }
        return self.parse(await self._with_retries(SERPAPI_URL, params))

    async def remaining_searches(self) -> int | None:
        """From the free account endpoint. The response holds the API key: only the number
        leaves this method, and the response is never logged or stored."""
        if not self.has_login:
            return None
        data = await self._with_retries(ACCOUNT_URL, {"api_key": self._key})
        left = data.get("total_searches_left")
        return int(left) if isinstance(left, (int, float)) else None

    # ----------------------------------------------------------------- helpers

    async def _with_retries(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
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
                    return await self._request(url, params)
        except _Retryable as exc:
            cls: type[SearchProviderError] = NoAnswerError if exc.sent else SearchProviderError
            if "429" in str(exc):
                cls = RateLimitedError
            raise cls(f"SerpAPI: {exc} (after {self.max_retries + 1} attempts)") from None
        raise AssertionError("unreachable")  # pragma: no cover

    def _wait(self, retry_state) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, _Retryable) and exc.retry_after is not None:
            return min(exc.retry_after, self.max_backoff)
        return min(self.backoff_base**retry_state.attempt_number, self.max_backoff)

    async def _request(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._client.get(url, params=params, timeout=self.timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:  # never sent
            raise _Retryable(f"network error ({type(exc).__name__})") from None
        except httpx.TimeoutException:
            raise _Retryable("request timed out", sent=True) from None
        except httpx.TransportError as exc:
            raise _Retryable(f"network error ({type(exc).__name__})", sent=True) from None

        try:
            data = resp.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        error = str(data.get("error") or "")
        low = error.lower()

        if resp.status_code == 401 or "invalid api key" in low:
            raise AuthError("SerpAPI rejected the API key. Check SERPAPI_KEY.")
        if "run out of searches" in low or "plan limit" in low:
            raise QuotaExceededError(f"SerpAPI account has no searches left: {error}")
        if resp.status_code == 429:
            raise _Retryable(
                "rate limited (HTTP 429)", parse_retry_after(resp.headers.get("Retry-After"))
            )
        if resp.status_code >= 500:
            raise _Retryable(
                f"server error (HTTP {resp.status_code})",
                parse_retry_after(resp.headers.get("Retry-After")),
            )
        if resp.status_code >= 400:
            raise SearchProviderError(
                f"SerpAPI returned HTTP {resp.status_code}: {error or 'no details'}"
            )
        if error:
            if "hasn't returned any results" in low:
                return {"organic_results": []}
            raise SearchProviderError(f"SerpAPI error: {error}")
        return data

    def _redact(self, value: Any) -> Any:
        """Remove the API key wherever it appears, so the response can be saved."""
        if isinstance(value, dict):
            return {k: self._redact(v) for k, v in value.items() if k.lower() != "api_key"}
        if isinstance(value, list):
            return [self._redact(v) for v in value]
        return value.replace(self._key, "REDACTED") if isinstance(value, str) else value

    def parse(self, data: dict[str, Any]) -> SearchPage:
        page = parse_response(data)
        return replace(page, raw=self._redact(data))


def parse_response(data: dict[str, Any]) -> SearchPage:
    """Organic results of a (live or saved) SerpAPI response."""
    results: list[SearchResult] = []
    for item in data.get("organic_results") or []:
        link = item.get("link")
        if not link:
            continue
        results.append(
            SearchResult(
                url=link,
                title=item.get("title") or "",
                snippet=item.get("snippet") or "",
                position=item.get("position"),
            )
        )
    pagination = data.get("serpapi_pagination") or data.get("pagination") or {}
    return SearchPage(results=results, has_more=bool(pagination.get("next")) and bool(results))
