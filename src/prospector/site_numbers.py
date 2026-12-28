"""Numbers about the marketplace's sites that their own pages do not tell: estimated traffic,
backlinks, spam score (DataForSEO, paid) and the age of the domain (registries, free).

Every answer is saved before the next question is asked, with its date, so nothing that was
paid for is lost or bought again when a later question fails.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from prospector.discovery.providers.dataforseo import NUMBERS, DataForSeoProvider, numbers_price
from prospector.domain_age import registration_dates
from prospector.outputs.sites import MARKET, site_ids
from prospector.storage import audit
from prospector.storage.db import session_scope
from prospector.storage.models import SiteNumbers, Website, utcnow

AT_ONCE = 1000  # sites per request: the API's limit
SURPRISE = 1.5  # an answer that costs this many times its price stops everything


@dataclass
class Report:
    sites: int = 0
    cost_usd: float = 0.0
    dates: int = 0
    stopped: str | None = None


@dataclass(frozen=True)
class Owed:
    """A site and the kinds of ``NUMBERS`` that it lacks, or has only old ones of."""

    website_id: int
    kinds: frozenset[str]


def _rounds(owed: dict[str, Owed]) -> Iterator[tuple[list[str], dict[str, list[str]]]]:
    """Up to ``AT_ONCE`` domains, and for each kind of number those of them to ask about."""
    domains = list(owed)
    for start in range(0, len(domains), AT_ONCE):
        part = domains[start : start + AT_ONCE]
        asks = {what: [d for d in part if what in owed[d].kinds] for what in NUMBERS}
        yield part, {what: some for what, some in asks.items() if some}


def cost(owed: dict[str, Owed]) -> float:
    """What it costs to buy exactly this, in USD."""
    return sum(numbers_price(w, len(some)) for _, asks in _rounds(owed) for w, some in asks.items())


def price(sites: int) -> float:
    """What all paid numbers of so many new sites cost, in USD."""
    return cost({str(i): Owed(i, frozenset(NUMBERS)) for i in range(sites)})


def sites_without(session: Session, column, older_than_days: int) -> dict[str, int]:
    """Domain -> id of the marketplace's sites whose ``column`` date is missing or old."""
    limit = utcnow() - timedelta(days=older_than_days)
    stmt = (
        select(Website.domain, Website.id)
        .outerjoin(SiteNumbers, SiteNumbers.website_id == Website.id)
        .where(Website.id.in_(site_ids(session, MARKET)), or_(column.is_(None), column < limit))
        .order_by(Website.domain)
    )
    return dict(session.execute(stmt).tuples().all())


def missing(
    session: Session, only: Collection[int] | None = None, older_than_days: int = 90
) -> dict[str, Owed]:
    """The sites (of ``only``) whose paid numbers are missing or old, and which of them are."""
    sites = sites_without(session, SiteNumbers.checked_at, older_than_days)
    if only is not None:
        wanted = set(only)
        sites = {d: i for d, i in sites.items() if i in wanted}
    limit = utcnow() - timedelta(days=older_than_days)
    # only a purchase that broke off leaves rows with some kinds newer than the row itself
    stmt = select(SiteNumbers.website_id, SiteNumbers.asked).where(SiteNumbers.asked.is_not(None))
    asked = {i: dates or {} for i, dates in session.execute(stmt)}
    out = {}
    for domain, website_id in sites.items():
        dates = asked.get(website_id, {})
        new = {w for w, day in dates.items() if datetime.fromisoformat(day) >= limit}
        out[domain] = Owed(website_id, frozenset(NUMBERS) - new)
    return out


def _save(session: Session, website_id: int, **values: object) -> None:
    row = session.get(SiteNumbers, website_id)
    if row is None:
        if session.get(Website, website_id) is None:  # deleted in the meantime
            return
        row = SiteNumbers(website_id=website_id)
        session.add(row)
    for name, value in values.items():
        setattr(row, name, value)


async def _paid(
    factory: sessionmaker[Session],
    provider: DataForSeoProvider,
    owed: dict[str, Owed],
    max_cost: float,
    report: Report,
) -> None:
    for part, asks in _rounds(owed):
        for what, some in asks.items():
            expected = numbers_price(what, len(some))
            if report.cost_usd + expected > max_cost + 1e-9:
                report.stopped = f"the limit of ${max_cost:.2f} would be passed"
                return
            answer, paid = await provider.site_numbers(what, some)
            report.cost_usd += paid
            with session_scope(factory) as s:
                for domain in some:
                    website_id = owed[domain].website_id
                    row = s.get(SiteNumbers, website_id)
                    # no data about a site is an answer too: it was paid for
                    asked = {**((row and row.asked) or {}), what: utcnow().isoformat()}
                    values = answer.get(domain) or dict.fromkeys(NUMBERS[what].fields)
                    _save(s, website_id, asked=asked, **values)
            if paid > expected * SURPRISE:
                report.stopped = f"{what} cost ${paid:.3f} instead of ${expected:.3f}"
                return
        with session_scope(factory) as s:
            for domain in part:
                row = s.get(SiteNumbers, owed[domain].website_id)
                if row is not None:  # as old as its oldest number
                    dates = [datetime.fromisoformat((row.asked or {})[w]) for w in NUMBERS]
                    row.checked_at = min(dates)
        report.sites += len(part)


def update_numbers(
    factory: sessionmaker[Session],
    provider: DataForSeoProvider | None,
    *,
    max_cost: float,
    older_than_days: int = 90,
    only: Collection[int] | None = None,
    report: Report | None = None,
    actor: str = "cli",
    say: Callable[[str], None] = lambda _: None,
    transport: httpx.AsyncBaseTransport | None = None,
    sleep=asyncio.sleep,
) -> Report:
    """``provider`` None: only the free part. ``only``: no other sites than these. ``report``
    is filled in on the way, for a caller who wants to know it even after an error."""
    report = report or Report()
    with session_scope(factory) as s:
        paid = missing(s, only, older_than_days)
        # a registration date does not change: asked once more only if there was no answer
        ages = sites_without(s, SiteNumbers.age_checked_at, 3650)
    if only is not None:
        wanted = set(only)
        ages = {d: i for d, i in ages.items() if i in wanted}

    async def go() -> None:
        if provider is not None and paid:
            say(f"Traffic, backlinks and spam score for {len(paid)} sites ...")
            async with provider:
                await _paid(factory, provider, paid, max_cost, report)
        if ages:
            say(f"Domain age for {len(ages)} sites, one a second ...")

            def found(domain, day) -> None:
                with session_scope(factory) as s:
                    _save(s, ages[domain], registered_on=day, age_checked_at=utcnow())
                report.dates += day is not None

            await registration_dates(
                ages, found, today=utcnow().date(), transport=transport, sleep=sleep
            )

    try:
        asyncio.run(go())
    finally:  # also when it broke off: what was spent stays on record
        if report.cost_usd or report.dates:
            new = {
                "sites": report.sites,
                "cost_usd": round(report.cost_usd, 4),
                "dates": report.dates,
            }
            with session_scope(factory) as s:
                audit.record(s, actor, "numbers.update", "sites", "-", new=new)
    return report
