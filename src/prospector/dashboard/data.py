"""Reads for the dashboard: database rows in, API schemas out. Nothing here changes data."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from prospector.dashboard import schemas as api
from prospector.extractors.articles import BODY_ZONES, NOFOLLOW_RELS, REDIRECT
from prospector.outputs.causes import cause_of
from prospector.outputs.sites import SiteFilter, explain_label, list_sites, pipeline_counts
from prospector.outputs.stats import collect_stats
from prospector.storage import audit
from prospector.storage.models import (
    ACTIVE_RUN_STATES,
    Contact,
    CrawlLog,
    CrawlRun,
    DeadLetter,
    GuestPostPage,
    ItemState,
    LinkPolicy,
    RunItem,
    RunStatus,
    SampleArticle,
    SiteNumbers,
    Website,
    utcnow,
)
from prospector.storage.review import ReviewItem, review_queue

EXAMPLES = 5  # sites named per cause

# ---------------------------------------------------------------------------- runs


def runs_out(session: Session, runs: Sequence[CrawlRun]) -> list[api.RunOut]:
    ids = [r.run_id for r in runs]
    counts: dict[str, dict[tuple[str, str | None], int]] = defaultdict(dict)
    stmt = (
        select(RunItem.run_id, RunItem.state, RunItem.outcome, func.count())
        .where(RunItem.run_id.in_(ids))
        .group_by(RunItem.run_id, RunItem.state, RunItem.outcome)
    )
    for run_id, state, outcome, n in session.execute(stmt):
        counts[run_id][(state, outcome)] = n
    crawling: dict[str, list[str]] = defaultdict(list)
    active = [r.run_id for r in runs if r.status in ACTIVE_RUN_STATES]
    if active:
        stmt = (
            select(RunItem.run_id, Website.domain)
            .join(Website, Website.id == RunItem.website_id)
            .where(RunItem.run_id.in_(active), RunItem.state == ItemState.RUNNING.value)
            .order_by(RunItem.updated_at)
        )
        for run_id, domain in session.execute(stmt):
            crawling[run_id].append(domain)
    newest = session.execute(select(func.max(CrawlRun.started_at))).scalar_one()
    return [_run_out(r, counts[r.run_id], crawling[r.run_id], newest) for r in runs]


def _run_out(
    r: CrawlRun, counts: dict[tuple[str, str | None], int], crawling: list[str], newest
) -> api.RunOut:
    def outcome(*names: str) -> int:
        return sum(n for (_, o), n in counts.items() if o in names)

    newest = newest.replace(tzinfo=r.started_at.tzinfo) if newest.tzinfo is None else newest
    ended = r.finished_at or (r.state_changed_at if r.status == "paused" else utcnow())
    over = (ItemState.DONE.value, ItemState.DEAD.value)
    can_resume = r.status == RunStatus.PAUSED.value or (
        r.status == RunStatus.FAILED.value and r.started_at == newest
    )
    return api.RunOut(
        run_id=r.run_id,
        status=r.status,
        phase=r.phase,
        source=r.source,
        requested_by=r.requested_by,
        niches=r.niches or [],
        pages=r.pages,
        site_limit=r.site_limit,
        searches_planned=r.searches_planned,
        searches_used=r.searches_used,
        cost_usd=round(r.cost_usd, 4),
        message=r.message or None,
        started_at=r.started_at,
        finished_at=r.finished_at,
        seconds=max(0, int((ended - r.started_at).total_seconds())),
        total=sum(counts.values()),
        finished=sum(n for (state, _), n in counts.items() if state in over),
        crawled=outcome("crawled"),
        skipped=outcome("skipped", "blocked"),
        failed=outcome("failed"),
        crawling=crawling,
        can_pause=r.status in ("queued", "running"),
        can_resume=can_resume,
        can_stop=r.status in ("queued", "running", "pausing", "paused"),
    )


def run_list(session: Session, limit: int, offset: int) -> api.RunList:
    total = session.execute(select(func.count()).select_from(CrawlRun)).scalar_one()
    stmt = select(CrawlRun).order_by(CrawlRun.started_at.desc()).limit(limit).offset(offset)
    return api.RunList(total=total, runs=runs_out(session, session.execute(stmt).scalars().all()))


def _group(rows, *, temporary: Collection[str] | None = None) -> list[api.CauseOut]:
    """(domain, text) rows -> causes, most frequent first."""
    found: dict[str, api.CauseOut] = {}
    for domain, text in rows:
        cause = cause_of(text, temporary=None if temporary is None else domain in temporary)
        out = found.setdefault(
            cause.key,
            api.CauseOut(
                key=cause.key, label=cause.label, temporary=cause.temporary, count=0, sites=[]
            ),
        )
        out.count += 1
        if len(out.sites) < EXAMPLES:
            out.sites.append(domain)
    return sorted(found.values(), key=lambda c: -c.count)


def run_detail(session: Session, run_id: str) -> api.RunDetail | None:
    run = session.get(CrawlRun, run_id, populate_existing=True)
    if run is None:
        return None
    base = (
        select(Website.domain, func.coalesce(RunItem.last_error, Website.skip_reason))
        .join(RunItem, RunItem.website_id == Website.id)
        .where(RunItem.run_id == run_id)
        .order_by(Website.domain)
    )
    failed = session.execute(base.where(RunItem.outcome == "failed")).all()
    skipped = session.execute(
        select(Website.domain, Website.skip_reason)
        .join(RunItem, RunItem.website_id == Website.id)
        .where(RunItem.run_id == run_id, RunItem.outcome.in_(["skipped", "blocked"]))
        .order_by(Website.domain)
    ).all()
    stmt = select(Website.domain).join(DeadLetter, DeadLetter.website_id == Website.id)
    retryable = set(session.execute(stmt.where(DeadLetter.run_id == run_id)).scalars())
    return api.RunDetail(
        run=runs_out(session, [run])[0],
        failures=_group(failed, temporary=retryable),
        skipped=_group(skipped),
        retryable=len(retryable),
    )


# ----------------------------------------------------------------------------- log

_STAGES = {
    "robots": "robots.txt",
    "homepage": "Homepage",
    "terms": "Terms page",
    "guidelines": "Guidelines page",
    "contact": "Contact page",
    "about": "About page",
    "article": "Article",
    "listing": "Guest post listing",
    "feed": "News feed",
    "sitemap": "Sitemap",
    "search": "Search",
    "extract": "Facts extracted",
    "classify": "Links classified",
    "store": "Saved",
    "job": "Site",
}
_WARNINGS = {
    "http_error", "robots_disallowed", "skipped", "retrying", "redirect_offsite", "refused",
    "stopped",
}  # fmt: skip


def _log_line(row: CrawlLog, domain: str | None) -> api.LogLine:
    stage = _STAGES.get(row.stage.removesuffix(":js"), row.stage)
    if row.status == "ok" and row.stage == "job":
        text = "Site finished"
    elif row.status == "ok":
        text = stage
    elif row.status == "robots_disallowed":
        text = f"{stage}: {row.error or 'not allowed by robots.txt'}"
    elif row.status == "retrying":
        text = f"Will try again later: {row.error}"
    elif row.status == "stopped":
        text = "Stopped"
    else:
        text = f"{stage}: {row.error or row.status.replace('_', ' ')}"
    details = [str(row.http_status)] if row.http_status else []
    if row.duration_ms is not None:
        ms = row.duration_ms
        details.append(f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms} ms")
    if details:
        text += f" ({', '.join(details)})"
    level = "info" if row.status == "ok" else "warning" if row.status in _WARNINGS else "error"
    return api.LogLine(
        id=row.id, at=row.created_at, level=level, site=domain, text=text, url=row.url
    )


def log_page(
    session: Session,
    run_id: str,
    *,
    after: int | None = None,
    before: int | None = None,
    site: str = "",
    level: str | None = None,
    limit: int = 300,
) -> api.LogPage:
    """The newest lines, or those after / before a known one; oldest first."""
    stmt = (
        select(CrawlLog, Website.domain)
        .outerjoin(Website, Website.id == CrawlLog.website_id)
        .where(CrawlLog.run_id == run_id)
    )
    if site.strip():
        stmt = stmt.where(Website.domain.contains(site.strip().lower(), autoescape=True))
    if level == "error":
        stmt = stmt.where(CrawlLog.status.not_in(["ok", *_WARNINGS]))
    elif level == "warning":
        stmt = stmt.where(CrawlLog.status != "ok")
    if after is not None:
        rows = session.execute(
            stmt.where(CrawlLog.id > after).order_by(CrawlLog.id).limit(limit)
        ).all()
        return api.LogPage(lines=[_log_line(r, d) for r, d in rows], more=False)
    if before is not None:
        stmt = stmt.where(CrawlLog.id < before)
    rows = session.execute(stmt.order_by(CrawlLog.id.desc()).limit(limit + 1)).all()
    lines = [_log_line(r, d) for r, d in reversed(rows[:limit])]
    return api.LogPage(lines=lines, more=len(rows) > limit)


# --------------------------------------------------------------------------- sites


def site_page(session: Session, flt: SiteFilter, total: int, **page) -> api.SitePage:
    rows = [api.SiteRow(**r) for r in list_sites(session, flt, **page)]
    return api.SitePage(total=total, offset=page["offset"], rows=rows)


def _numbers(n: SiteNumbers | None) -> api.NumbersOut | None:
    if n is None:
        return None
    return api.NumbersOut(**{name: getattr(n, name) for name in api.NumbersOut.model_fields})


def market_page(session: Session, flt: SiteFilter, total: int, **page) -> api.MarketPage:
    rows = list_sites(session, flt, **page)
    ids = [r["id"] for r in rows]
    of_site = Website.id.in_(ids)
    sites = {w.id: w for w in session.execute(select(Website).where(of_site)).scalars()}
    pages: dict[int, GuestPostPage] = {}
    stmt = select(GuestPostPage).where(GuestPostPage.website_id.in_(ids))
    for g in session.execute(stmt.order_by(GuestPostPage.updated_at, GuestPostPage.id)).scalars():
        pages[g.website_id] = g  # the newest wins
    emails = dict(
        session.execute(
            select(Contact.website_id, func.count())
            .where(Contact.website_id.in_(ids), Contact.type == "email")
            .group_by(Contact.website_id)
        ).all()
    )
    stmt = select(SiteNumbers).where(SiteNumbers.website_id.in_(ids))
    numbers = {n.website_id: n for n in session.execute(stmt).scalars()}
    samples: dict[int, tuple[str, str | None]] = {}
    stmt = (
        select(SampleArticle.website_id, SampleArticle.url, SampleArticle.title)
        .where(SampleArticle.website_id.in_(ids), SampleArticle.guest_sign.is_not(None))
        .order_by(SampleArticle.published_at.is_not(None), SampleArticle.published_at)
    )
    for site_id, url, title in session.execute(stmt):
        samples[site_id] = (url, title)
    out = []
    for r in rows:
        w, g = sites.get(r["id"]), pages.get(r["id"])
        if w is None or g is None:  # a worker changed the site between two of these queries
            continue
        url, title = samples.get(w.id, (None, None))
        out.append(
            api.MarketSite(
                **r,
                language=w.language,
                country=w.country,
                first_seen=w.first_seen,
                guide_url=g.url,
                pricing_text=g.pricing_source_text,
                word_count=g.word_count_rule,
                topics=g.accepted_topics or [],
                emails=emails.get(w.id, 0),
                sample_url=url,
                sample_title=title,
                numbers=_numbers(numbers.get(w.id)),
            )
        )
    return api.MarketPage(total=total, offset=page["offset"], rows=out)


def _article(a: SampleArticle) -> api.Article:
    # a page-level nofollow (meta tag or header) switches every link off; the counts know
    page_off = a.dofollow_links == 0
    links = [
        api.ArticleLink(
            url=lk["url"],
            anchor=lk.get("anchor") or "",
            rel=lk.get("rel") or [],
            followed=lk["zone"] != REDIRECT
            and not page_off
            and not NOFOLLOW_RELS & set(lk.get("rel") or []),
            redirect=lk["zone"] == REDIRECT,
        )
        for lk in a.links or []
        if lk.get("zone") in BODY_ZONES | {REDIRECT}
    ]
    return api.Article(
        url=a.url,
        title=a.title,
        published_at=a.published_at,
        noindex=a.noindex,
        guest_sign=a.guest_sign,
        followed=a.dofollow_domains,
        not_followed=a.nofollow_domains,
        links=links,
    )


def _policy(w: Website, p: LinkPolicy) -> api.Policy:
    doubtful = p.needs_review or p.confidence < 0.6
    return api.Policy(
        label=p.final_label,
        confidence=p.confidence,
        reason=explain_label(p),
        needs_review=p.needs_review,
        why_doubtful=ReviewItem(w, p).why() if doubtful else None,
        auto_label=p.auto_label,
        auto_confidence=p.auto_confidence,
        manual_label=p.manual_label,
        manual_by=p.manual_by,
        reviewed_at=p.reviewed_at,
        note=p.review_note,
        stated=p.stated_policy,
        sentence=p.stated_evidence,
        sentence_url=p.stated_source_url,
        followed_sites=p.observed_dofollow,
        not_followed_sites=p.observed_nofollow,
        bio_followed=p.bio_dofollow,
        bio_total=p.bio_dofollow + p.bio_nofollow,
        article_followed=p.body_dofollow,
        article_total=p.body_dofollow + p.body_nofollow,
        newest_article=p.newest_article,
    )


def _history(session: Session, website_id: int) -> list[api.Crawl]:
    pages = (
        select(CrawlLog.run_id, func.count(func.distinct(CrawlLog.url)).label("pages"))
        .where(
            CrawlLog.website_id == website_id,
            CrawlLog.http_status.is_not(None),
            CrawlLog.stage != "robots",
        )
        .group_by(CrawlLog.run_id)
        .subquery()
    )
    stmt = (
        select(RunItem, func.coalesce(pages.c.pages, 0))
        .outerjoin(pages, pages.c.run_id == RunItem.run_id)
        .where(RunItem.website_id == website_id)
        .order_by(RunItem.updated_at.desc())
        .limit(20)
    )
    return [
        api.Crawl(
            run_id=item.run_id,
            at=item.updated_at,
            outcome=item.outcome or item.state,
            pages=n,
            error=item.last_error if item.outcome == "failed" else None,
        )
        for item, n in session.execute(stmt)
    ]


def site_detail(session: Session, website_id: int) -> api.SiteDetail | None:
    rows = list_sites(session, SiteFilter(ids=[website_id]), limit=1)
    w = session.get(Website, website_id, populate_existing=True)
    if not rows or w is None:
        return None
    p = session.execute(
        select(LinkPolicy).where(LinkPolicy.website_id == website_id)
    ).scalar_one_or_none()
    page = session.execute(
        select(GuestPostPage)
        .where(GuestPostPage.website_id == website_id)
        .order_by(GuestPostPage.updated_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    articles = session.execute(
        select(SampleArticle)
        .where(SampleArticle.website_id == website_id)
        .order_by(SampleArticle.id)
    ).scalars()
    contacts = session.execute(
        select(Contact).where(Contact.website_id == website_id).order_by(Contact.type, Contact.id)
    ).scalars()
    changes = audit.for_target(session, "site", website_id)
    last_label = next((c for c in changes if c.action.startswith("label.")), None)
    return api.SiteDetail(
        site=api.SiteRow(**rows[0]),
        language=w.language,
        country=w.country,
        first_seen=w.first_seen,
        policy=_policy(w, p) if p is not None else None,
        articles=[_article(a) for a in articles],
        guidelines=api.Guidelines(
            url=page.url,
            summary=page.guidelines_summary,
            topics=page.accepted_topics or [],
            word_count=page.word_count_rule,
            pricing=page.pricing,
            pricing_text=page.pricing_source_text,
        )
        if page is not None
        else None,
        contacts=[
            api.ContactOut(type=c.type, value=c.value, source_url=c.source_url) for c in contacts
        ],
        history=_history(session, website_id),
        changes=[
            api.Change(at=c.at, actor=c.actor, action=c.action, old=c.old, new=c.new, note=c.note)
            for c in changes[:20]
        ],
        can_undo=last_label is not None and last_label.action == "label.set",
        numbers=_numbers(session.get(SiteNumbers, website_id)),
    )


def review_page(session: Session, total: int, limit: int, skip: set[int]) -> api.ReviewQueue:
    queue = review_queue(session, limit=limit + len(skip))
    ids = [item.website.id for item in queue if item.website.id not in skip]
    sites = [d for i in ids[:limit] if (d := site_detail(session, i)) is not None]
    return api.ReviewQueue(total=total, sites=sites)


# ------------------------------------------------------------------------ overview


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def attention(
    session: Session, *, review: int, workers: list[dict], search: api.SearchStatus,
    run: api.RunOut | None, active: bool, usual_searches: int, demo: bool = False,
) -> list[api.Attention]:  # fmt: skip
    out: list[api.Attention] = []

    def add(kind: str, level: str, text: str, action: str, href: str) -> None:
        out.append(api.Attention(kind=kind, level=level, text=text, action=action, href=href))

    online = sum(w["online"] for w in workers)
    offline = len(workers) - online
    if demo:
        pass  # no workers and no searches there
    elif not online:
        text = "No worker is online. Start one with: docker compose up -d worker"
        add("workers", "error" if active else "warning", text, "", "")
    elif offline:
        add("workers", "warning", f"{_plural(offline, 'worker')} went offline.", "", "")
    if run is not None and run.message:
        add("run", "warning", run.message, "Open run", f"/runs/{run.run_id}")
    left = [n for n in (search.left, search.budget_left) if n is not None]
    if demo:
        pass
    elif search.configured and left and min(left) < usual_searches:
        text = f"{_plural(min(left), 'search', 'searches')} left; a full run uses up to "
        add("searches", "warning", f"{text}{usual_searches}.", "Settings", "/settings")
    elif not search.configured:
        add("searches", "warning", "The search login is missing.", "Settings", "/settings")
    stmt = select(Website.domain, DeadLetter.error).join(
        DeadLetter, DeadLetter.website_id == Website.id
    )
    causes = _group(session.execute(stmt.where(Website.excluded.is_(False))).all())
    if causes:
        total = sum(c.count for c in causes)
        why = [f"{c.label[0].lower()}{c.label[1:]} ({c.count:,})" for c in causes[:3]]
        more = ", and other causes" if len(causes) > 3 else ""
        text = f"{_plural(total, 'site')} failed for now: {', '.join(why)}{more}."
        add("failures", "warning", text, "See sites", "/sites?status=failed")
    if review:
        text = f"{_plural(review, 'site needs', 'sites need')} your decision."
        add("review", "warning", text, "Review", "/review")
    return out


def overview(
    session: Session, *, demo: bool, workers: list[dict], search: api.SearchStatus,
    usual_searches: int, now: datetime | None = None,
) -> api.Overview:  # fmt: skip
    stats = collect_stats(session)
    stmt = select(CrawlRun).order_by(
        CrawlRun.status.in_(ACTIVE_RUN_STATES).desc(), CrawlRun.started_at.desc()
    )
    row = session.execute(stmt.limit(1)).scalar_one_or_none()
    run = runs_out(session, [row])[0] if row is not None else None
    active = row is not None and row.status in ACTIVE_RUN_STATES
    results = []
    for niche, labels in sorted(stats.labels_by_niche.items()):
        n = {name: labels.get(name, 0) for name in ("dofollow", "mixed", "nofollow", "unknown")}
        results.append(api.NicheLabels(niche=niche, total=sum(n.values()), **n))
    last_log = session.execute(select(func.max(CrawlLog.id))).scalar_one() or 0
    return api.Overview(
        demo=demo,
        at=now or utcnow(),
        run=run,
        active=active,
        pipeline=pipeline_counts(session),
        attention=attention(
            session, review=stats.review_queue, workers=workers, search=search, run=run,
            active=active, usual_searches=usual_searches, demo=demo,
        ),
        results=results,
        review=stats.review_queue,
        workers=[
            api.WorkerOut(
                name=w["name"], online=w["online"], seen_at=w["seen_at"], domain=w["domain"]
            )
            for w in workers
        ],
        search=search,
        last_log_id=last_log,
    )  # fmt: skip
