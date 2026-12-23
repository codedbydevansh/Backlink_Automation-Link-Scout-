"""Observed link policy: what the sample articles actually do.

Only guest articles count (see ``extractors/guest_signs.py``). How a site links in its own
articles does not tell what a guest author gets; without a guest article nothing was observed.

Counts only external links in the article body (and the author bio inside it): nav,
header, footer, sidebar, comment and social links, and same-site links, are excluded
by the article extractor's zones. A link is nofollow if its rel contains nofollow,
sponsored or ugc; a page-level meta robots / X-Robots-Tag nofollow makes them all nofollow.

Each external domain counts once per article, so one article with 20 links to the same
site cannot decide the label. The raw link counts are kept next to it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from prospector.extractors.articles import BODY_ZONES, ArticleData

MIN_LINKS = 3  # fewer than this is no evidence: treated as not observed


@dataclass(frozen=True)
class ObservedResult:
    dofollow: int = 0  # unique external domains per article, summed over articles
    nofollow: int = 0
    articles: int = 0  # guest articles that had at least one counted link
    raw_dofollow: int = 0  # every counted link, repeats included
    raw_nofollow: int = 0
    other_articles: int = 0  # read, but without a sign that a guest wrote them: not counted

    @property
    def total(self) -> int:
        return self.dofollow + self.nofollow

    @property
    def ratio(self) -> float | None:
        """Share of dofollow domains; None when too little was observed to judge."""
        return self.dofollow / self.total if self.total >= MIN_LINKS else None


def observed_policy(articles: Iterable[ArticleData]) -> ObservedResult:
    dofollow = nofollow = with_links = raw_dofollow = raw_nofollow = others = 0
    for article in articles:
        if article.guest_sign is None:
            others += 1
            continue
        total, do, no = article.domain_counts(BODY_ZONES)
        dofollow += do
        nofollow += no
        with_links += total > 0
        _, do, no = article.counts(BODY_ZONES)
        raw_dofollow += do
        raw_nofollow += no
    return ObservedResult(dofollow, nofollow, with_links, raw_dofollow, raw_nofollow, others)


def observed_from_counts(rows: Iterable[tuple[int, int]]) -> ObservedResult:
    """Same, from stored (dofollow_domains, nofollow_domains) rows of guest articles."""
    dofollow = nofollow = with_links = 0
    for do, no in rows:
        dofollow += do
        nofollow += no
        with_links += (do + no) > 0
    return ObservedResult(dofollow, nofollow, with_links)
