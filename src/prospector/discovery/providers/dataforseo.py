"""DataForSEO SERP provider - stub.

DataForSEO's SERP API is task-based (submit a task, then fetch results). When this is
implemented, add the provider's API host to the compliance test's reviewed allow-list,
because task submission uses HTTP POST to the *search API*, never to a prospect's site.
"""

from __future__ import annotations

from prospector.discovery.providers.base import FatalProviderError, SearchPage, SearchProvider


class DataForSeoProvider(SearchProvider):
    name = "dataforseo"

    def __init__(self, login: str | None = None, password: str | None = None) -> None:
        self.login = login
        self.password = password

    async def search(self, query: str, page: int = 1) -> SearchPage:
        raise FatalProviderError(
            "The DataForSEO provider is not implemented yet. "
            "Set search.provider: serpapi in config.yaml."
        )
