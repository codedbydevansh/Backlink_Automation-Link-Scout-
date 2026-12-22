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


class SearchProviderError(Exception):
    """A single search request failed; discovery moves on to the next query."""


class RateLimitedError(SearchProviderError):
    """Still rate-limited after all retries."""


class FatalProviderError(SearchProviderError):
    """Continuing would be pointless (bad key, no credits): stop the whole run."""


class AuthError(FatalProviderError):
    pass


class QuotaExceededError(FatalProviderError):
    pass


class SearchProvider(ABC):
    """One page of organic results per call. Pages are 1-based."""

    name: str

    @abstractmethod
    async def search(self, query: str, page: int = 1) -> SearchPage: ...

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
