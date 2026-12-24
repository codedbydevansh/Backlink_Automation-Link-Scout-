"""Manual review queue: sites whose link label a human should check.

A site is in the queue when its link policy has ``needs_review`` (stated and observed
disagree, or a new crawl contradicts a label set by hand) or ``confidence`` is below
``REVIEW_CONFIDENCE``.
Flagged sites come first, then the least certain.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from prospector.storage.models import (
    FinalLabel,
    GuestPostPage,
    LinkPolicy,
    SampleArticle,
    SiteStatus,
    Website,
)
from prospector.storage.repositories import Repos

REVIEW_CONFIDENCE = 0.6
LABELS = [label.value for label in FinalLabel]


@dataclass
class ReviewItem:
    website: Website
    policy: LinkPolicy
    guidelines: list[GuestPostPage] = field(default_factory=list)
    articles: list[SampleArticle] = field(default_factory=list)

    @property
    def domain(self) -> str:
        return self.website.domain

    def why(self) -> str:
        p = self.policy
        if p.manual_label is not None and p.needs_review:
            return f"you said {p.manual_label}, a new crawl says {p.auto_label}"
        if p.observed_ratio is None and p.stated_policy == "not_mentioned":
            if not p.guest_articles:
                return "no guest article found, and no written link policy"
            return "no usable link evidence found"
        if p.observed_ratio is None:
            return "stated policy only, too few links observed"
        said = {"sponsored": "nofollow", "ugc": "nofollow"}.get(p.stated_policy, p.stated_policy)
        if p.needs_review and said not in ("not_mentioned", p.final_label):
            return f"stated {p.stated_policy} disagrees with observed {p.final_label}"
        if p.weak_evidence:
            return p.weak_evidence
        return f"low confidence ({p.confidence:.2f})"


def _queue_filter():
    return and_(
        # a site reviewed before comes back only when a new crawl contradicts the person
        or_(LinkPolicy.needs_review.is_(True), LinkPolicy.confidence < REVIEW_CONFIDENCE),
        Website.status == SiteStatus.CRAWLED.value,
        Website.excluded.is_(False),
    )


def _queue_stmt(niche: str | None, label: str | None) -> Select:
    stmt = select(Website, LinkPolicy).join(LinkPolicy, LinkPolicy.website_id == Website.id)
    stmt = stmt.where(_queue_filter())
    if niche:
        stmt = stmt.where(func.lower(Website.niche) == niche.strip().lower())
    if label:
        stmt = stmt.where(LinkPolicy.final_label == label)
    return stmt


def review_queue(
    session: Session,
    *,
    limit: int | None = None,
    niche: str | None = None,
    label: str | None = None,
) -> list[ReviewItem]:
    stmt = _queue_stmt(niche, label).order_by(
        LinkPolicy.needs_review.desc(), LinkPolicy.confidence.asc(), Website.domain
    )
    if limit:
        stmt = stmt.limit(limit)
    rows = session.execute(stmt).all()
    ids = [website.id for website, _ in rows]
    pages = _by_site(session, GuestPostPage, ids)
    articles = _by_site(session, SampleArticle, ids)
    return [
        ReviewItem(
            website,
            policy,
            sorted(pages.get(website.id, []), key=lambda p: p.id),
            sorted(articles.get(website.id, []), key=lambda a: a.url),
        )
        for website, policy in rows
    ]


def _by_site(session: Session, model: type, ids: list[int]) -> dict[int, list]:
    """All rows of these sites with a few questions to the database, not one per site."""
    found: dict[int, list] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        for row in session.execute(select(model).where(model.website_id.in_(chunk))).scalars():
            found.setdefault(row.website_id, []).append(row)
    return found


def queue_size(session: Session, *, niche: str | None = None, label: str | None = None) -> int:
    stmt = select(func.count()).select_from(_queue_stmt(niche, label).subquery())
    return session.execute(stmt).scalar_one()


def review_item(session: Session, domain: str) -> ReviewItem | None:
    """Any crawled site with a link policy, queued or not (to re-review on purpose)."""
    repos = Repos(session)
    website = repos.websites.get(domain)
    if website is None:
        return None
    policy = repos.link_policies.get(website.id)
    if policy is None:
        return None
    return ReviewItem(
        website,
        policy,
        repos.guest_post_pages.for_site(website.id),
        sorted(repos.sample_articles.for_site(website.id), key=lambda a: a.url),
    )


def format_item(item: ReviewItem, *, max_links: int = 6) -> list[str]:
    """Plain-text evidence for the CLI (and any other text UI)."""
    w, p = item.website, item.policy
    ratio = "n/a" if p.observed_ratio is None else f"{p.observed_ratio:.2f}"
    lines = [
        f"{w.domain}  ({w.site_name or 'no name'}; niche: {w.niche or '-'})",
        f"  Label: {p.final_label}   confidence {p.confidence:.2f}"
        + ("   NEEDS REVIEW" if p.needs_review else ""),
        f"  Why queued: {item.why()}",
        f"  Stated: {p.stated_policy}" + (f' - "{p.stated_evidence}"' if p.stated_evidence else ""),
    ]
    for page in item.guidelines:
        lines.append(f"  Guidelines: {page.url}  (pricing: {page.pricing})")
        if page.guidelines_summary:
            lines.append(f"    {page.guidelines_summary}")
    lines.append(
        f"  Observed: {p.observed_dofollow} dofollow / {p.observed_nofollow} nofollow "
        f"domains (ratio {ratio}) in {len(item.articles)} sample articles; "
        f"raw links {p.raw_dofollow} / {p.raw_nofollow}"
    )
    for art in item.articles:
        lines.append(
            f"    - {art.url}  [{art.dofollow_links} follow, {art.nofollow_links} nofollow]"
        )
        body = [lk for lk in (art.links or []) if lk.get("zone") in ("body", "bio")]
        for lk in body[:max_links]:
            rel = ",".join(lk.get("rel") or []) or "follow"
            lines.append(f"        {lk['zone']}: {lk['url']}  rel={rel}")
        if len(body) > max_links:
            lines.append(f"        ... {len(body) - max_links} more")
    if p.review_note:
        lines.append(f"  Previous note: {p.review_note}")
    return lines
