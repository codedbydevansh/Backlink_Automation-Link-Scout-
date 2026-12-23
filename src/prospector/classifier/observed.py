"""Observed link policy: what the sample articles actually do.

Only guest articles count (see ``extractors/guest_signs.py``). How a site links in its own
articles does not tell what a guest author gets; without a guest article nothing was observed.

Counts only external links in the article body and the author bio: nav, header, footer,
sidebar, comment and social links, and same-site links, are excluded by the article
extractor's zones. A link is nofollow if its rel contains nofollow, sponsored or ugc; a
page-level meta robots / X-Robots-Tag nofollow makes them all nofollow.

Each external domain counts once per article, so one article with 20 links to the same
site cannot decide the label. The raw link counts are kept next to it. Bio and article are
also counted apart, because many sites treat them differently.

Policies change: if the last 12 months give enough evidence, older articles are left out.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from prospector.extractors.articles import BODY_ZONES, ArticleData
from prospector.storage.models import utcnow

MIN_LINKS = 3  # fewer than this is no evidence: treated as not observed
MIN_BIO_LINKS = 2  # a guest article has one or two of them
MIN_ARTICLES = 2  # one article can be an exception
RECENT = timedelta(days=365)
OLD = timedelta(days=2 * 365)
ONE_SIDED = 0.7  # share of all links that one article may have


@dataclass(frozen=True)
class Count:
    dofollow: int = 0
    nofollow: int = 0

    @property
    def total(self) -> int:
        return self.dofollow + self.nofollow


@dataclass(frozen=True)
class ObservedResult:
    dofollow: int = 0  # unique external domains per article, summed over articles
    nofollow: int = 0
    articles: int = 0  # guest articles that had at least one counted link
    raw_dofollow: int = 0  # every counted link, repeats included
    raw_nofollow: int = 0
    other_articles: int = 0  # read, but without a sign that a guest wrote them: not counted
    bio: Count = field(default_factory=Count)
    body: Count = field(default_factory=Count)
    largest_article: int = 0  # linked domains of the article that has most
    newest: datetime | None = None  # of the counted articles, if any has a date
    old: bool = False  # the newest one is more than two years old

    @property
    def total(self) -> int:
        return self.dofollow + self.nofollow

    @property
    def ratio(self) -> float | None:
        """Share of dofollow domains; None when too little was observed to judge."""
        return self.dofollow / self.total if self.total >= MIN_LINKS else None

    @property
    def one_sided(self) -> bool:
        """One article decides nearly alone."""
        return self.articles < MIN_ARTICLES or self.largest_article > ONE_SIDED * self.total


def _count(articles: Sequence[ArticleData], others: int, now: datetime) -> ObservedResult:
    def add(zones: set[str]) -> tuple[Count, list[int]]:
        counts = [a.domain_counts(zones) for a in articles]
        return Count(sum(c[1] for c in counts), sum(c[2] for c in counts)), [c[0] for c in counts]

    every, sizes = add(BODY_ZONES)
    raw = [a.counts(BODY_ZONES) for a in articles]
    dates = [a.published_at for a, size in zip(articles, sizes, strict=True)
             if size and a.published_at]  # fmt: skip
    newest = max(dates, default=None)
    return ObservedResult(
        dofollow=every.dofollow,
        nofollow=every.nofollow,
        articles=sum(size > 0 for size in sizes),
        raw_dofollow=sum(r[1] for r in raw),
        raw_nofollow=sum(r[2] for r in raw),
        other_articles=others,
        bio=add({"bio"})[0],
        body=add(BODY_ZONES - {"bio"})[0],
        largest_article=max(sizes, default=0),
        newest=newest,
        old=newest is not None and now - newest > OLD,
    )


def observed_policy(articles: Iterable[ArticleData], now: datetime | None = None) -> ObservedResult:
    now = now or utcnow()
    every = list(articles)
    guests = [a for a in every if a.guest_sign is not None]
    others = len(every) - len(guests)
    recent = [a for a in guests if a.published_at and now - a.published_at <= RECENT]
    if len(recent) < len(guests):
        newer = _count(recent, others, now)
        if newer.ratio is not None and newer.articles >= MIN_ARTICLES:
            return newer
    return _count(guests, others, now)


def observed_from_counts(rows: Iterable[tuple[int, int]]) -> ObservedResult:
    """Same, from stored (dofollow_domains, nofollow_domains) rows of guest articles."""
    rows = [(do, no) for do, no in rows if do + no]
    return ObservedResult(
        sum(do for do, _ in rows),
        sum(no for _, no in rows),
        len(rows),
        largest_article=max((do + no for do, no in rows), default=0),
    )
