"""Search provider interface. Implementations must only *read* search results."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SearchResult:
    url: str
    title: str = ""
    snippet: str = ""
    position: int | None = None


@dataclass(frozen=True)
class SearchPage:
    results: list[SearchResult] = field(default_factory=list)
    has_more: bool = False
    raw: dict[str, Any] | None = None  # the provider's response, without credentials
    # results on each page, when one request returned several (each page is a paid search)
    page_counts: tuple[int, ...] = ()
    cost_usd: float = 0.0  # what the provider says it charged, if it says so


class SearchProviderError(Exception):
    """A single search request failed; discovery moves on to the next query."""


class RateLimitedError(SearchProviderError):
    """Still rate-limited after all retries."""


class NoAnswerError(SearchProviderError):
    """Sent, but no answer came back: it may have been charged."""


class FatalProviderError(SearchProviderError):
    """Continuing would be pointless (bad key, no credits): stop the whole run."""


class AuthError(FatalProviderError):
    pass


class QuotaExceededError(FatalProviderError):
    pass


class SearchProvider(ABC):
    """One page of organic results per call. Pages are 1-based."""

    name: str
    pages_per_request: int = 1  # pages that one ``search`` call returns and bills
    has_login: bool = True  # False in the dashboard's container: only the workers have it

    @abstractmethod
    async def search(self, query: str, page: int = 1) -> SearchPage: ...

    def estimate_cost(self, query: str) -> float | None:
        """Most one ``search`` call can cost in USD; None for plans billed per search."""
        return None

    async def remaining_searches(self) -> int | None:
        """Paid searches left on the account; None if the provider cannot tell.
        Must not cost a search."""
        return None

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release network resources."""

    async def __aenter__(self) -> SearchProvider:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()
