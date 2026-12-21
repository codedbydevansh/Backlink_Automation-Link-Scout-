"""SerpAPI (https://serpapi.com) Google organic results.

The API key travels as a query parameter, so error messages are built by hand and never
include the request URL, and httpx's request logging is kept at WARNING.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt

from prospector.discovery.providers.base import (
    AuthError,
    QuotaExceededError,
    RateLimitedError,
    SearchPage,
    SearchProvider,
    SearchProviderError,
    SearchResult,
)
from prospector.http_utils import parse_retry_after

SERPAPI_URL = "https://serpapi.com/search.json"
GOOGLE_PAGE_SIZE = 10

# httpx logs full request URLs at INFO, which would include api_key.
logging.getLogger("httpx").setLevel(logging.WARNING)


class _Retryable(Exception):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class SerpApiProvider(SearchProvider):
    name = "serpapi"

    def __init__(
        self,
        api_key: str,
        *,
        results_per_page: int = GOOGLE_PAGE_SIZE,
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
        self.results_per_page = results_per_page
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
            "start": (page - 1) * self.results_per_page,
            "api_key": self._key,
        }
        if self.results_per_page != GOOGLE_PAGE_SIZE:
            params["num"] = self.results_per_page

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
                    data = await self._request(params)
        except _Retryable as exc:
            cls = RateLimitedError if "429" in str(exc) else SearchProviderError
            raise cls(f"SerpAPI: {exc} (after {self.max_retries + 1} attempts)") from None
        return self._parse(data)

    # ----------------------------------------------------------------- helpers

    def _wait(self, retry_state) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, _Retryable) and exc.retry_after is not None:
            return min(exc.retry_after, self.max_backoff)
        return min(self.backoff_base**retry_state.attempt_number, self.max_backoff)

    async def _request(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._client.get(SERPAPI_URL, params=params, timeout=self.timeout)
        except httpx.TimeoutException:
            raise _Retryable("request timed out") from None
        except httpx.TransportError as exc:
            raise _Retryable(f"network error ({type(exc).__name__})") from None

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

    @staticmethod
    def _parse(data: dict[str, Any]) -> SearchPage:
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
