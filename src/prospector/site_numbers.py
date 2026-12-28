"""Numbers about the marketplace's sites that their own pages do not tell: estimated traffic,
backlinks, spam score (DataForSEO, paid) and the age of the domain (registries, free).

Every answer is saved before the next question is asked, so nothing that was paid for is lost.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import timedelta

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


def price(sites: int) -> float:
    """What the paid numbers of so many sites cost, in USD."""
    sizes = [min(AT_ONCE, sites - start) for start in range(0, sites, AT_ONCE)]
    return sum(numbers_price(what, size) for size in sizes for what in NUMBERS)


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


def missing(session: Session, only: Collection[int] | None, older_than_days: int = 90) -> set[int]:
    """The sites (of ``only``) whose paid numbers are missing or old."""
    found = set(sites_without(session, SiteNumbers.checked_at, older_than_days).values())
    return found if only is None else found & set(only)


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
    sites: dict[str, int],
    max_cost: float,
    report: Report,
) -> None:
    domains = list(sites)
    for start in range(0, len(domains), AT_ONCE):
        part = domains[start : start + AT_ONCE]
        for what in NUMBERS:
            expected = numbers_price(what, len(part))
            if report.cost_usd + expected > max_cost + 1e-9:
                report.stopped = f"the limit of ${max_cost:.2f} would be passed"
                return
            answer, cost = await provider.site_numbers(what, part)
            report.cost_usd += cost
            with session_scope(factory) as s:
                for domain in part:
                    empty = dict.fromkeys(NUMBERS[what].fields)
                    _save(s, sites[domain], **(answer.get(domain) or empty))
            if cost > expected * SURPRISE:
                report.stopped = f"{what} cost ${cost:.3f} instead of ${expected:.3f}"
                return
        with session_scope(factory) as s:
            for domain in part:
                _save(s, sites[domain], checked_at=utcnow())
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
        paid = sites_without(s, SiteNumbers.checked_at, older_than_days)
        # a registration date does not change: asked once more only if there was no answer
        ages = sites_without(s, SiteNumbers.age_checked_at, 3650)
    if only is not None:
        wanted = set(only)
        paid = {d: i for d, i in paid.items() if i in wanted}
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
