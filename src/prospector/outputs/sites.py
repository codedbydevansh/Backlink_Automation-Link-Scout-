"""The list of sites: one filter for the dashboard's table, its bulk actions and its export."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, and_, case, exists, func, or_, select
from sqlalchemy.orm import Session

from prospector.storage.models import (
    Contact,
    FinalLabel,
    GuestPostPage,
    ItemState,
    LinkPolicy,
    RunItem,
    SiteNumbers,
    SiteStatus,
    Website,
)
from prospector.storage.review import REVIEW_CONFIDENCE

NO_VALUE = "none"  # "no niche", "not labelled yet", "no guest-post page"

# The pipeline strip: name -> what belongs to it. Every count there opens this filter.
STAGES = (
    "discovered", "queued", "crawling", "classified", "stored", "skipped", "failed",
)  # fmt: skip


@dataclass(frozen=True)
class SiteFilter:
    q: str = ""
    niche: Sequence[str] = ()
    category: Sequence[str] = ()
    language: Sequence[str] = ()
    label: Sequence[str] = ()
    status: Sequence[str] = ()
    pricing: Sequence[str] = ()
    has: Sequence[str] = ()  # email, form, guidelines
    min_confidence: float | None = None
    stage: str | None = None
    review: bool = False
    run_id: str | None = None
    excluded: bool = False
    shortlisted: bool = False
    # sites without that number are left out
    min_traffic: int | None = None
    min_rank: int | None = None
    max_spam: int | None = None
    ids: Sequence[int] | None = field(default=None)


def _has_contact(kind: str):
    return exists().where(Contact.website_id == Website.id, Contact.type == kind)


def _any_of(column, values: Sequence[str]):
    """``column IN values``, where "none" stands for an empty value."""
    named = [v for v in values if v != NO_VALUE]
    parts = [column.in_(named)] if named else []
    if NO_VALUE in values:
        parts.append(column.is_(None))
    return or_(*parts)


PRICING = (
    select(GuestPostPage.pricing)
    .where(GuestPostPage.website_id == Website.id)
    .order_by(GuestPostPage.updated_at.desc(), GuestPostPage.id.desc())
    .limit(1)
    .correlate(Website)
    .scalar_subquery()
)
_CRAWLING = exists().where(
    RunItem.website_id == Website.id, RunItem.state == ItemState.RUNNING.value
)
NEEDS_REVIEW = and_(
    or_(LinkPolicy.needs_review.is_(True), LinkPolicy.confidence < REVIEW_CONFIDENCE),
    Website.status == SiteStatus.CRAWLED.value,
)


def _stage(name: str):
    crawled = Website.status == SiteStatus.CRAWLED.value
    return {
        "discovered": True,
        "queued": and_(Website.status == SiteStatus.NEW.value, ~_CRAWLING),
        "crawling": _CRAWLING,
        "classified": and_(crawled, LinkPolicy.final_label != FinalLabel.UNKNOWN.value),
        "stored": crawled,
        "skipped": Website.status.in_([SiteStatus.SKIPPED.value, SiteStatus.BLOCKED.value]),
        "failed": Website.status == SiteStatus.FAILED.value,
    }[name]


def _filtered(stmt: Select, flt: SiteFilter) -> Select:
    if flt.ids is not None:
        return stmt.where(Website.id.in_(list(flt.ids)))
    where = [Website.excluded.is_(flt.excluded)]
    if text := flt.q.strip().lower():
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(
            or_(
                func.lower(Website.domain).like(like, escape="\\"),
                func.lower(Website.site_name).like(like, escape="\\"),
            )
        )
    if flt.niche:
        where.append(_any_of(Website.niche, flt.niche))
    if flt.category:
        where.append(_any_of(Website.category, flt.category))
    if flt.language:
        where.append(_any_of(Website.language, flt.language))
    if flt.label:
        where.append(_any_of(LinkPolicy.final_label, flt.label))
    if flt.status:
        where.append(Website.status.in_(list(flt.status)))
    if flt.pricing:
        where.append(_any_of(PRICING, flt.pricing))
    for kind in flt.has:
        page = exists().where(GuestPostPage.website_id == Website.id)
        where.append(page if kind == "guidelines" else _has_contact(kind))
    if flt.min_confidence is not None:
        where.append(LinkPolicy.confidence >= flt.min_confidence)
    if flt.stage and flt.stage != "discovered":
        where.append(_stage(flt.stage))
    if flt.shortlisted:
        where.append(Website.shortlisted.is_(True))
    limits = []
    if flt.min_traffic is not None:
        limits.append(SiteNumbers.traffic >= flt.min_traffic)
    if flt.min_rank is not None:
        limits.append(SiteNumbers.link_rank >= flt.min_rank)
    if flt.max_spam is not None:
        limits.append(SiteNumbers.spam_score <= flt.max_spam)
    if limits:
        where.append(exists().where(SiteNumbers.website_id == Website.id, *limits))
    if flt.review:
        where.append(NEEDS_REVIEW)
    if flt.run_id:
        where.append(exists().where(RunItem.website_id == Website.id, RunItem.run_id == flt.run_id))
    return stmt.where(*where)


def _base(*columns) -> Select:
    return (
        select(*columns)
        .select_from(Website)
        .outerjoin(LinkPolicy, LinkPolicy.website_id == Website.id)
    )


def _number(column):
    """For sorting."""
    stmt = select(column).where(SiteNumbers.website_id == Website.id)
    return stmt.correlate(Website).scalar_subquery()


_LABEL_ORDER = case(
    {"dofollow": 0, "mixed": 1, "nofollow": 2, "unknown": 3}, value=LinkPolicy.final_label, else_=4
)
SORTS: dict[str, Any] = {
    "domain": Website.domain,
    "niche": Website.niche,
    "label": _LABEL_ORDER,
    "confidence": LinkPolicy.confidence,
    "pricing": PRICING,
    "last_crawled": Website.last_crawled,
    "first_seen": Website.first_seen,
    "category": Website.category,
    "traffic": _number(SiteNumbers.traffic),
    "link_rank": _number(SiteNumbers.link_rank),
    "linking_sites": _number(SiteNumbers.linking_sites),
    "spam_score": _number(SiteNumbers.spam_score),
    "registered_on": _number(SiteNumbers.registered_on),
    "status": Website.status,
}


def count_sites(session: Session, flt: SiteFilter) -> int:
    return session.execute(_filtered(_base(func.count()), flt)).scalar_one()


def site_ids(session: Session, flt: SiteFilter) -> list[int]:
    return list(session.execute(_filtered(_base(Website.id), flt).order_by(Website.id)).scalars())


def list_sites(
    session: Session,
    flt: SiteFilter,
    *,
    sort: str = "confidence",
    descending: bool = True,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    column = SORTS[sort]
    order = column.desc() if descending else column.asc()
    stmt = _filtered(
        _base(
            Website,
            LinkPolicy,
            PRICING.label("pricing"),
            _has_contact("email").label("email"),
            _has_contact("form").label("form"),
        ),
        flt,
    )
    # sites without a value always come last
    stmt = stmt.order_by(column.is_(None), order, Website.domain).limit(limit).offset(offset)
    rows = []
    for w, p, pricing, email, form in session.execute(stmt):
        rows.append(
            {
                "id": w.id,
                "domain": w.domain,
                "site_name": w.site_name,
                "niche": w.niche,
                "status": w.status,
                "reason": w.skip_reason,
                "label": p.final_label if p else None,
                "confidence": p.confidence if p else None,
                "manual": bool(p and p.manual_label),
                "needs_review": bool(p and p.needs_review),
                "pricing": pricing,
                "contacts": [k for k, found in (("email", email), ("form", form)) if found],
                "last_crawled": w.last_crawled,
                "excluded": w.excluded,
                "category": w.category,
                "shortlisted": w.shortlisted,
            }
        )
    names = ("link_rank", "traffic", "spam_score")
    stmt = select(SiteNumbers).where(SiteNumbers.website_id.in_([r["id"] for r in rows]))
    numbers = {n.website_id: n for n in session.execute(stmt).scalars()}
    for r in rows:
        r |= {name: getattr(numbers.get(r["id"]), name, None) for name in names}
    return rows


def pipeline_counts(session: Session) -> dict[str, int]:
    """One query for the whole strip; the same conditions as the filters it links to."""
    columns = [
        func.count().label(name) if name == "discovered" else func.count(
            case((_stage(name), 1))
        ).label(name)
        for name in STAGES
    ]  # fmt: skip
    row = session.execute(_filtered(_base(*columns), SiteFilter())).one()
    return dict(row._mapping)


MARKET = SiteFilter(stage="stored", has=("guidelines",))  # sites that take guest posts


def facets(session: Session, flt: SiteFilter | None = None) -> dict[str, dict[str, int]]:
    """How many sites each filter value has, for the filter menus."""
    flt = flt or SiteFilter()
    out: dict[str, dict[str, int]] = {}
    for name, column in (
        ("niche", Website.niche),
        ("category", Website.category),
        ("language", Website.language),
        ("label", LinkPolicy.final_label),
        ("status", Website.status),
        ("pricing", PRICING),
    ):
        value = column.label("value")
        sub = _filtered(_base(value), flt).subquery()
        stmt = select(sub.c.value, func.count()).group_by(sub.c.value)
        out[name] = {v or NO_VALUE: n for v, n in session.execute(stmt)}
    return out


def explain_label(p: LinkPolicy) -> str:
    """Why this label, in one plain sentence."""
    said = "different things about its links" if p.stated_policy == "mixed" else p.stated_policy
    seen = p.observed_dofollow + p.observed_nofollow
    links = f"{p.observed_dofollow} of {seen} linked sites are followed"
    if p.manual_label is not None:
        who = f"Set by {p.manual_by}" if p.manual_by else "Set by hand"
        if p.needs_review:
            return f"{who}. A new crawl suggests {p.auto_label} instead."
        return f"{who}."
    if p.observed_ratio is None and not p.guest_articles:
        if p.stated_policy == "not_mentioned":
            return "The site states no link policy, and no guest article was found to check."
        return f"The site says {said}, but no guest article was found to confirm it."
    if p.observed_ratio is None:
        few = f"only {seen} link{'s' if seen != 1 else ''} to other sites" if seen else (
            "no links to other sites"
        )  # fmt: skip
        if p.stated_policy == "not_mentioned":
            return f"The site states no link policy, and its guest articles have {few}."
        return f"The site says {said}, but its guest articles have {few} to confirm it."
    if p.weak_evidence:
        links += f" ({p.weak_evidence})"
    bio, body = p.bio_dofollow + p.bio_nofollow, p.body_dofollow + p.body_nofollow
    if p.final_label == "mixed" and bio and body:
        links += (
            f"; in the author box {p.bio_dofollow} of {bio}, in the article {p.body_dofollow}"
            f" of {body}"
        )
    if p.stated_policy == "not_mentioned":
        return f"{links}. The site itself states no link policy."
    same = {"sponsored": "nofollow", "ugc": "nofollow"}.get(p.stated_policy, p.stated_policy)
    if same == p.final_label:
        return f"The site says {said}, and its links agree: {links}."
    return f"The site says {said}, but {links}."
