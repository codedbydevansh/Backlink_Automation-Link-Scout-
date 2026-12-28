"""Lead rows: one row per crawled site, contacts joined. Shared by CSV, Sheet, dashboard."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from prospector.storage.models import (
    Contact,
    ContactType,
    FinalLabel,
    GuestPostPage,
    LinkPolicy,
    SampleArticle,
    SiteNumbers,
    SiteStatus,
    Website,
)

COLUMNS = [
    "domain",
    "site_name",
    "niche",
    "category",
    "language",
    "country",
    "final_label",
    "confidence",
    "needs_review",
    "reviewed",
    "review_note",
    "stated_policy",
    "stated_evidence",
    "stated_source_url",
    "observed_dofollow",
    "observed_nofollow",
    "observed_ratio",
    "raw_dofollow",
    "raw_nofollow",
    "guidelines_url",
    "pricing",
    "pricing_source_text",
    "word_count_rule",
    "accepted_topics",
    "guidelines_summary",
    "emails",
    "contact_forms",
    "socials",
    "editors",
    "contact_source_urls",
    "sample_articles",
    "monthly_traffic",
    "google_keywords",
    "linking_sites",
    "backlinks",
    "link_rank",
    "spam_score",
    "domain_registered",
    "first_seen",
    "last_crawled",
]
SEP = "; "
# Spreadsheet apps run cells starting with these as formulas. Leads are scraped from the
# web, so a hostile page could plant "=HYPERLINK(...)" or "=cmd|..." in a cell.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


# stands in for the policy of a site that was not crawled
_NOT_CLASSIFIED = LinkPolicy(
    final_label="", confidence=0.0, needs_review=False, stated_policy="", observed_dofollow=0,
    observed_nofollow=0, raw_dofollow=0, raw_nofollow=0,
)  # fmt: skip


@dataclass(frozen=True)
class LeadFilter:
    niche: str | None = None
    label: FinalLabel | str | None = None
    min_confidence: float | None = None
    search: str | None = None  # substring of domain or site name

    def __post_init__(self) -> None:
        if self.label is not None:
            object.__setattr__(self, "label", FinalLabel(self.label))
        if self.min_confidence is not None and not 0 <= self.min_confidence <= 1:
            raise ValueError("min_confidence must be between 0 and 1")


def safe_cell(value: object) -> object:
    """Neutralise spreadsheet formulas in text; numbers and booleans pass through."""
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def _fmt_dt(value: datetime | None) -> str:
    return value.isoformat(timespec="seconds") if value else ""


def _or_empty(value: int | None) -> int | str:
    return "" if value is None else value  # 0 is a number too


def lead_rows(
    session: Session, flt: LeadFilter | None = None, *, ids: Collection[int] | None = None
) -> list[dict[str, object]]:
    """Crawled sites with a link classification, best leads first. With ``ids``: exactly these
    sites, also those that were never crawled (their label columns are empty)."""
    flt = flt or LeadFilter()
    stmt = select(Website, LinkPolicy).outerjoin(LinkPolicy, LinkPolicy.website_id == Website.id)
    if ids is not None:
        stmt = stmt.where(Website.id.in_(list(ids)))
    else:
        stmt = stmt.where(
            LinkPolicy.id.is_not(None),
            Website.status == SiteStatus.CRAWLED.value,
            Website.excluded.is_(False),
        )
    if flt.niche:
        stmt = stmt.where(func.lower(Website.niche) == flt.niche.strip().lower())
    if flt.label is not None:
        stmt = stmt.where(LinkPolicy.final_label == flt.label.value)
    if flt.min_confidence is not None:
        stmt = stmt.where(LinkPolicy.confidence >= flt.min_confidence)
    if flt.search:
        like = f"%{flt.search.strip().lower()}%"
        stmt = stmt.where(
            or_(func.lower(Website.domain).like(like), func.lower(Website.site_name).like(like))
        )
    stmt = stmt.order_by(
        LinkPolicy.confidence.is_(None), LinkPolicy.confidence.desc(), Website.domain
    )
    sites = session.execute(stmt).all()
    if not sites:
        return []
    ids = [w.id for w, _ in sites]

    pages: dict[int, GuestPostPage] = {}
    for page in session.execute(
        select(GuestPostPage)
        .where(GuestPostPage.website_id.in_(ids))
        .order_by(GuestPostPage.updated_at, GuestPostPage.id)
    ).scalars():
        pages[page.website_id] = page  # newest wins

    contacts: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    sources: dict[int, list[str]] = defaultdict(list)
    for c in session.execute(
        select(Contact).where(Contact.website_id.in_(ids)).order_by(Contact.id)
    ).scalars():
        contacts[c.website_id][c.type].append(c.value)
        if c.source_url not in sources[c.website_id]:
            sources[c.website_id].append(c.source_url)

    article_counts = dict(
        session.execute(
            select(SampleArticle.website_id, func.count())
            .where(SampleArticle.website_id.in_(ids))
            .group_by(SampleArticle.website_id)
        ).all()
    )

    stmt = select(SiteNumbers).where(SiteNumbers.website_id.in_(ids))
    numbers = {n.website_id: n for n in session.execute(stmt).scalars()}

    rows = []
    for w, p in sites:
        n = numbers.get(w.id) or SiteNumbers()
        p = p or _NOT_CLASSIFIED
        page = pages.get(w.id)
        found = contacts.get(w.id, {})
        rows.append(
            {
                "domain": w.domain,
                "site_name": w.site_name or "",
                "niche": w.niche or "",
                "category": w.category or "",
                "language": w.language or "",
                "country": w.country or "",
                "final_label": p.final_label,
                "confidence": round(p.confidence, 2),
                "needs_review": bool(p.needs_review),
                "reviewed": p.reviewed_at is not None,
                "review_note": p.review_note or "",
                "stated_policy": p.stated_policy,
                "stated_evidence": p.stated_evidence or "",
                "stated_source_url": p.stated_source_url or "",
                "observed_dofollow": p.observed_dofollow,
                "observed_nofollow": p.observed_nofollow,
                "observed_ratio": "" if p.observed_ratio is None else round(p.observed_ratio, 2),
                "raw_dofollow": p.raw_dofollow,
                "raw_nofollow": p.raw_nofollow,
                "guidelines_url": page.url if page else "",
                "pricing": page.pricing if page else "",
                "pricing_source_text": (page.pricing_source_text or "") if page else "",
                "word_count_rule": (page.word_count_rule or "") if page else "",
                "accepted_topics": SEP.join(page.accepted_topics or []) if page else "",
                "guidelines_summary": (page.guidelines_summary or "") if page else "",
                "emails": SEP.join(found.get(ContactType.EMAIL.value, [])),
                "contact_forms": SEP.join(found.get(ContactType.FORM.value, [])),
                "socials": SEP.join(found.get(ContactType.SOCIAL.value, [])),
                "editors": SEP.join(found.get(ContactType.EDITOR.value, [])),
                "contact_source_urls": SEP.join(sources.get(w.id, [])),
                "sample_articles": article_counts.get(w.id, 0),
                "monthly_traffic": _or_empty(n.traffic),
                "google_keywords": _or_empty(n.keywords),
                "linking_sites": _or_empty(n.linking_sites),
                "backlinks": _or_empty(n.backlinks),
                "link_rank": _or_empty(n.link_rank),
                "spam_score": _or_empty(n.spam_score),
                "domain_registered": n.registered_on.isoformat() if n.registered_on else "",
                "first_seen": _fmt_dt(w.first_seen),
                "last_crawled": _fmt_dt(w.last_crawled),
            }
        )
    return rows


def as_table(rows: list[dict[str, object]]) -> list[list[object]]:
    """Header + rows with formula-safe cells (for CSV and Sheets)."""
    return [COLUMNS] + [[safe_cell(row[col]) for col in COLUMNS] for row in rows]
