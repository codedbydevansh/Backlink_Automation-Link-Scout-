"""Search provider interface. Implementations must only *read* search results."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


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

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release network resources."""

    async def __aenter__(self) -> SearchProvider:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()
