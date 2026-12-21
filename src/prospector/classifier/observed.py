"""Observed link policy: what the sample articles actually do.

Counts only external links in the article body (and the author bio inside it): nav,
header, footer, sidebar, comment and social links, and same-site links, are excluded
by the article extractor's zones. A link is nofollow if its rel contains nofollow,
sponsored or ugc; a page-level meta robots / X-Robots-Tag nofollow makes them all nofollow.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from prospector.extractors.articles import BODY_ZONES, ArticleData


@dataclass(frozen=True)
class ObservedResult:
    dofollow: int = 0
    nofollow: int = 0
    articles: int = 0  # articles that had at least one counted link

    @property
    def total(self) -> int:
        return self.dofollow + self.nofollow

    @property
    def ratio(self) -> float | None:
        """Share of dofollow links; None when nothing was observed."""
        return self.dofollow / self.total if self.total else None


def observed_policy(articles: Iterable[ArticleData]) -> ObservedResult:
    dofollow = nofollow = with_links = 0
    for article in articles:
        total, do, no = article.counts(BODY_ZONES)
        dofollow += do
        nofollow += no
        with_links += total > 0
    return ObservedResult(dofollow, nofollow, with_links)


def observed_from_counts(rows: Iterable[tuple[int, int]]) -> ObservedResult:
    """Same, from stored (dofollow_links, nofollow_links) sample_articles rows."""
    dofollow = nofollow = with_links = 0
    for do, no in rows:
        dofollow += do
        nofollow += no
        with_links += (do + no) > 0
    return ObservedResult(dofollow, nofollow, with_links)
