"""Domains that are never prospects: social networks, publishing platforms, marketplaces."""

from __future__ import annotations

from collections.abc import Iterable

from prospector.domain_utils import try_normalise_domain

# Always blocked, whatever config.yaml says. config `blocklist:` adds to this.
BASE_BLOCKLIST: frozenset[str] = frozenset(
    {
        # social / community
        "facebook.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "linkedin.com",
        "pinterest.com",
        "tiktok.com",
        "youtube.com",
        "reddit.com",
        "quora.com",
        "tumblr.com",
        "threads.net",
        # publishing platforms
        "medium.com",
        "substack.com",
        "wikipedia.org",
        "wikihow.com",
        # marketplaces / big retail
        "amazon.com",
        "amazon.in",
        "amazon.co.uk",
        "ebay.com",
        "etsy.com",
        "alibaba.com",
        "aliexpress.com",
        "flipkart.com",
        "fiverr.com",
        "upwork.com",
        "freelancer.com",
        # search engines / app stores
        "google.com",
        "bing.com",
        "apple.com",
    }
)


class Blocklist:
    def __init__(self, extra: Iterable[str] = (), *, include_base: bool = True) -> None:
        domains = set(BASE_BLOCKLIST) if include_base else set()
        for entry in extra:
            d = try_normalise_domain(entry)
            if d:
                domains.add(d)
        self._domains = frozenset(domains)

    def __contains__(self, domain: str) -> bool:
        return self.is_blocked(domain)

    def __len__(self) -> int:
        return len(self._domains)

    def is_blocked(self, domain: str) -> bool:
        """``domain`` must already be normalised. Sub-sites of a blocked domain
        (e.g. ``foo.substack.com`` when listed as its own site) are blocked too."""
        if domain in self._domains:
            return True
        return any(domain.endswith("." + d) for d in self._domains)
