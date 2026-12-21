"""Search providers. Pick one with ``search.provider`` in config.yaml."""

from __future__ import annotations

from prospector.config import AppContext, ConfigError
from prospector.discovery.providers.base import (
    AuthError,
    FatalProviderError,
    QuotaExceededError,
    RateLimitedError,
    SearchPage,
    SearchProvider,
    SearchProviderError,
    SearchResult,
)
from prospector.discovery.providers.dataforseo import DataForSeoProvider
from prospector.discovery.providers.serpapi import SerpApiProvider

__all__ = [
    "AuthError",
    "DataForSeoProvider",
    "FatalProviderError",
    "QuotaExceededError",
    "RateLimitedError",
    "SearchPage",
    "SearchProvider",
    "SearchProviderError",
    "SearchResult",
    "SerpApiProvider",
    "make_provider",
]


def make_provider(ctx: AppContext) -> SearchProvider:
    """Build the provider named in config, with its credentials from .env."""
    search = ctx.config.search
    if search.provider == "serpapi":
        return SerpApiProvider(
            ctx.require_search_key().get_secret_value(),
            results_per_page=search.results_per_query,
            timeout=ctx.config.crawl.timeout,
        )
    if search.provider == "dataforseo":
        return DataForSeoProvider()
    raise ConfigError(f"unknown search provider {search.provider!r}")  # pragma: no cover
