"""Counts for `prospector stats` and the dashboard."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from prospector.storage.models import (
    Contact,
    CrawlRun,
    DeadLetter,
    LinkPolicy,
    Website,
)
from prospector.storage.repositories import SearchQueryRepo
from prospector.storage.review import queue_size

NO_NICHE = "(none)"


@dataclass
class Stats:
    sites_by_status: dict[str, int] = field(default_factory=dict)
    labels_by_niche: dict[str, dict[str, int]] = field(default_factory=dict)
    labels: dict[str, int] = field(default_factory=dict)
    contacts_by_type: dict[str, int] = field(default_factory=dict)
    sites_with_email: int = 0
    review_queue: int = 0
    reviewed: int = 0
    dead_letters: int = 0
    searches_this_month: int = 0
    search_budget: int | None = None
    last_run: dict[str, object] | None = None

    @property
    def total_sites(self) -> int:
        return sum(self.sites_by_status.values())


def collect_stats(
    session: Session, *, search_budget: int | None = None, now: datetime | None = None
) -> Stats:
    st = Stats(search_budget=search_budget)
    st.sites_by_status = dict(
        session.execute(
            select(Website.status, func.count())
            .where(Website.excluded.is_(False))
            .group_by(Website.status)
        ).all()
    )
    for niche, label, n in session.execute(
        select(Website.niche, LinkPolicy.final_label, func.count())
        .join(LinkPolicy, LinkPolicy.website_id == Website.id)
        .where(Website.excluded.is_(False))
        .group_by(Website.niche, LinkPolicy.final_label)
    ):
        st.labels_by_niche.setdefault(niche or NO_NICHE, {})[label] = n
        st.labels[label] = st.labels.get(label, 0) + n
    st.contacts_by_type = dict(
        session.execute(select(Contact.type, func.count()).group_by(Contact.type)).all()
    )
    st.sites_with_email = session.execute(
        select(func.count(func.distinct(Contact.website_id))).where(Contact.type == "email")
    ).scalar_one()
    st.review_queue = queue_size(session)
    st.reviewed = session.execute(
        select(func.count()).select_from(LinkPolicy).where(LinkPolicy.reviewed_at.is_not(None))
    ).scalar_one()
    st.dead_letters = session.execute(select(func.count()).select_from(DeadLetter)).scalar_one()
    st.searches_this_month = SearchQueryRepo(session).count_this_cycle(now=now)
    run = session.execute(
        select(CrawlRun).order_by(CrawlRun.started_at.desc()).limit(1)
    ).scalar_one_or_none()
    if run is not None:
        st.last_run = {
            "run_id": run.run_id,
            "status": run.status,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "total": run.total,
        }
    return st


def format_stats(st: Stats) -> list[str]:
    lines = [f"Sites: {st.total_sites}"]
    for status in ("new", "crawled", "skipped", "blocked", "failed"):
        lines.append(f"  {status:9} {st.sites_by_status.get(status, 0)}")
    labels = ("dofollow", "nofollow", "mixed", "unknown")
    lines.append("")
    lines.append("Link labels by niche:")
    header = f"  {'niche':24}" + "".join(f"{lb:>10}" for lb in labels) + f"{'total':>8}"
    lines.append(header)
    for niche in sorted(st.labels_by_niche):
        counts = st.labels_by_niche[niche]
        row = f"  {niche[:24]:24}" + "".join(f"{counts.get(lb, 0):>10}" for lb in labels)
        lines.append(row + f"{sum(counts.values()):>8}")
    if st.labels_by_niche:
        row = f"  {'all':24}" + "".join(f"{st.labels.get(lb, 0):>10}" for lb in labels)
        lines.append(row + f"{sum(st.labels.values()):>8}")
    lines.append("")
    c = st.contacts_by_type
    lines.append(
        f"Contacts: {c.get('email', 0)} emails ({st.sites_with_email} sites), "
        f"{c.get('form', 0)} forms, {c.get('social', 0)} socials, {c.get('editor', 0)} editors"
    )
    lines.append(f"Review queue: {st.review_queue} (reviewed so far: {st.reviewed})")
    lines.append(f"Dead letters: {st.dead_letters} (prospector retry-failed)")
    budget = f" of {st.search_budget}" if st.search_budget is not None else ""
    lines.append(f"Paid searches this month: {st.searches_this_month}{budget}")
    if st.last_run:
        r = st.last_run
        lines.append(
            f"Last run: {r['run_id']} {r['status']} ({r['total']} sites, started "
            f"{r['started_at']:%Y-%m-%d %H:%M} UTC)"
        )
    return lines
