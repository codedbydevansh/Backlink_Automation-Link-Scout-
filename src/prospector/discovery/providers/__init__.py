"""Search providers. Pick one with ``search.provider`` in config.yaml."""

from __future__ import annotations

from prospector.config import KEPT_ELSEWHERE, AppContext, ConfigError
from prospector.discovery.providers import dataforseo, serpapi
from prospector.discovery.providers.base import (
    AuthError,
    FatalProviderError,
    NoAnswerError,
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
    "NoAnswerError",
    "QuotaExceededError",
    "RateLimitedError",
    "SearchPage",
    "SearchProvider",
    "SearchProviderError",
    "SearchResult",
    "SerpApiProvider",
    "make_provider",
]


# search.provider -> how to read a saved response of that provider
RESPONSE_PARSERS = {
    "serpapi": serpapi.parse_response,
    "dataforseo": dataforseo.parse_response,
}


def make_provider(
    ctx: AppContext, *, pages: int | None = None, max_retries: int = 3
) -> SearchProvider:
    """Build the provider named in config, with its credentials from .env.

    ``pages``: pages per query (default ``search.max_pages``), for providers that fetch
    them all in one request.
    """
    search = ctx.config.search
    if search.provider == "serpapi":
        key = ctx.require_search_key().get_secret_value()
        provider: SearchProvider = SerpApiProvider(key, timeout=60, max_retries=max_retries)
        provider.has_login = key != KEPT_ELSEWHERE
        return provider
    if search.provider == "dataforseo":
        login, password = ctx.require_dataforseo_login()
        provider = DataForSeoProvider(
            login.get_secret_value(),
            password.get_secret_value(),
            pages=pages or search.max_pages,
            location_code=search.location_code,
            language_code=search.language_code,
            max_retries=max_retries,
        )
        provider.has_login = password.get_secret_value() != KEPT_ELSEWHERE
        return provider
    raise ConfigError(f"unknown search provider {search.provider!r}")  # pragma: no cover
