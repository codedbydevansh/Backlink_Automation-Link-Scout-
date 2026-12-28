"""Repository layer. Every write is an UPSERT keyed on the natural key, so re-running any
stage updates rows instead of duplicating them.

Repositories never commit: the caller owns the transaction (see ``db.session_scope``),
which lets a whole site be written atomically.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from enum import Enum, StrEnum
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from prospector.domain_utils import normalise_domain
from prospector.extractors.categories import categorise
from prospector.storage.models import (
    Base,
    Contact,
    ContactType,
    CrawlLog,
    FinalLabel,
    GuestPostPage,
    LinkPolicy,
    Pricing,
    SampleArticle,
    SearchQuery,
    SearchState,
    SiteStatus,
    StatedPolicy,
    Website,
    utcnow,
)


def build_upsert(
    dialect_name: str,
    model: type[Base],
    values: dict[str, Any],
    conflict_cols: Sequence[str],
    update_cols: Iterable[str] | None = None,
):
    """Build ``INSERT ... ON CONFLICT (conflict_cols) DO UPDATE ... RETURNING id``.

    ``update_cols`` defaults to every key in ``values`` that is not a conflict column.
    When there is nothing to update, the conflict column is "updated" to itself so the
    statement still RETURNs the existing id.
    """
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError(f"unsupported database dialect: {dialect_name}")
    values = clean_values(model, values)
    stmt = insert(model).values(**values)
    source = update_cols if update_cols is not None else values
    cols = [c for c in source if c not in conflict_cols]
    first = conflict_cols[0]
    set_ = {c: stmt.excluded[c] for c in cols} or {first: stmt.excluded[first]}
    stmt = stmt.on_conflict_do_update(index_elements=list(conflict_cols), set_=set_)
    return stmt.returning(model.id)


def upsert(
    session: Session,
    model: type[Base],
    values: dict[str, Any],
    conflict_cols: Sequence[str],
    update_cols: Iterable[str] | None = None,
) -> int:
    """Execute :func:`build_upsert` on the session's database; returns the row id."""
    dialect = session.get_bind().dialect.name
    stmt = build_upsert(dialect, model, values, conflict_cols, update_cols)
    return session.execute(stmt).scalar_one()


# PostgreSQL text cannot hold NUL, and a lone surrogate (from a broken "&#xD83D;") is not
# valid UTF-8. SQLite accepts both, so this is only visible on PostgreSQL.
_NOT_STORABLE = re.compile("[\x00\ud800-\udfff]")


def clean_text(value: Any) -> Any:
    """``value`` without characters PostgreSQL refuses; also inside lists and dicts."""
    if isinstance(value, str) and not isinstance(value, StrEnum):
        return _NOT_STORABLE.sub("", value)
    if isinstance(value, list):
        return [clean_text(v) for v in value]
    if isinstance(value, dict):
        return {clean_text(k): clean_text(v) for k, v in value.items()}
    return value


def clean_values(model: type[Base], values: dict[str, Any]) -> dict[str, Any]:
    """Text made storable, and cut to the column's length (PostgreSQL would refuse it)."""
    out = {}
    for name, value in values.items():
        value = clean_text(value)
        limit = getattr(model.__table__.columns[name].type, "length", None)
        out[name] = value[:limit] if limit and isinstance(value, str) else value
    return out


def _validate_columns(model: type[Base], fields: dict[str, Any]) -> None:
    unknown = set(fields) - set(model.__table__.columns.keys())
    if unknown:
        raise ValueError(f"unknown {model.__tablename__} columns: {sorted(unknown)}")


def _enum_value(enum, value: Any) -> str:
    return enum(value).value  # raises ValueError for unknown values


def months_ago(months: int, now: datetime | None = None) -> datetime:
    """Same day/time ``months`` calendar months earlier (clamped to the month's last day)."""
    if months < 0:
        raise ValueError("months must be >= 0")
    now = now or utcnow()
    total = now.year * 12 + (now.month - 1) - months
    year, month = divmod(total, 12)
    month += 1
    last_day = calendar.monthrange(year, month)[1]
    return now.replace(year=year, month=month, day=min(now.day, last_day))


def month_start(now: datetime | None = None) -> datetime:
    """Start of the current search cycle (calendar month, UTC)."""
    now = (now or utcnow()).astimezone(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def day_start(now: datetime | None = None) -> datetime:
    """Start of the day (UTC) that ``search.daily_budget`` counts."""
    now = (now or utcnow()).astimezone(UTC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


# ------------------------------------------------------------------------ websites


class WebsiteRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    def upsert(self, domain: str, **fields: Any) -> int:
        """Insert or update by domain. ``None`` values are ignored, so a partial update
        never wipes data written by another stage. ``first_seen`` is never overwritten."""
        fields = {k: v for k, v in fields.items() if v is not None}
        fields.pop("first_seen", None)
        _validate_columns(Website, fields)
        if "status" in fields:
            fields["status"] = _enum_value(SiteStatus, fields["status"])
        values = {"domain": normalise_domain(domain), **fields}
        return upsert(self.s, Website, values, ["domain"])

    def get(self, domain: str) -> Website | None:
        stmt = select(Website).where(Website.domain == normalise_domain(domain))
        return self.s.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()

    def get_by_id(self, website_id: int) -> Website | None:
        return self.s.get(Website, website_id, populate_existing=True)

    def set_status(
        self,
        website_id: int,
        status: SiteStatus | str,
        *,
        skip_reason: str | None = None,
        http_status: int | None = None,
        crawled_at: datetime | None = None,
    ) -> None:
        values: dict[str, Any] = {
            "status": _enum_value(SiteStatus, status),
            "skip_reason": skip_reason,
        }
        if http_status is not None:
            values["http_status"] = http_status
        if crawled_at is not None:
            values["last_crawled"] = crawled_at
        values = clean_values(Website, values)
        self.s.execute(update(Website).where(Website.id == website_id).values(**values))

    def set_info(self, website_id: int, **fields: Any) -> None:
        """Update site facts (site_name, language, country...); ``None`` keeps the old value."""
        fields = {k: v for k, v in fields.items() if v is not None}
        _validate_columns(Website, fields)
        if fields:
            fields = clean_values(Website, fields)
            self.s.execute(update(Website).where(Website.id == website_id).values(**fields))

    def set_found_category(self, website_id: int, category: str | None) -> None:
        """What a crawl found; never replaces a choice made by hand."""
        stmt = update(Website).where(Website.id == website_id, Website.category_by_hand.is_(False))
        self.s.execute(stmt.values(category=category))

    def fill_categories(self) -> int:
        """Categories for sites crawled before there were any, from what is stored about them.
        Reads no website. Returns how many sites got one."""
        stmt = select(Website).where(
            Website.status == SiteStatus.CRAWLED.value,
            Website.category.is_(None),
            Website.category_by_hand.is_(False),
        )
        stmt = stmt.options(
            selectinload(Website.guest_post_pages), selectinload(Website.sample_articles)
        )
        done = 0
        for w in self.s.execute(stmt).scalars():
            page = max(w.guest_post_pages, key=lambda g: (g.updated_at, g.id), default=None)
            w.category = categorise(
                name=w.site_name,
                topics=(page.accepted_topics or []) if page else [],
                titles=[a.title for a in w.sample_articles],
                summary=page.guidelines_summary if page else None,
            )
            done += w.category is not None
        return done

    def list_by_status(
        self, *statuses: SiteStatus | str, limit: int | None = None
    ) -> list[Website]:
        wanted = [_enum_value(SiteStatus, s) for s in statuses]
        stmt = select(Website).where(Website.status.in_(wanted), Website.excluded.is_(False))
        stmt = stmt.order_by(Website.id)
        if limit:
            stmt = stmt.limit(limit)
        return list(self.s.execute(stmt).scalars())

    def recently_crawled(
        self, domains: Iterable[str], days: int, now: datetime | None = None
    ) -> set[str]:
        """Subset of ``domains`` crawled within the last ``days`` days."""
        domains = list(domains)
        if not domains or days <= 0:
            return set()
        cutoff = (now or utcnow()) - timedelta(days=days)
        stmt = select(Website.domain).where(
            Website.domain.in_(domains), Website.last_crawled >= cutoff
        )
        return set(self.s.execute(stmt).scalars())

    def count_by_status(self) -> dict[str, int]:
        stmt = select(Website.status, func.count()).group_by(Website.status)
        return {status: n for status, n in self.s.execute(stmt)}


# ------------------------------------------------------------------ child entities


class GuestPostPageRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    def upsert(self, website_id: int, url: str, **fields: Any) -> int:
        _validate_columns(GuestPostPage, fields)
        if "pricing" in fields:
            fields["pricing"] = _enum_value(Pricing, fields["pricing"])
        values = {"website_id": website_id, "url": url, **fields, "updated_at": utcnow()}
        return upsert(self.s, GuestPostPage, values, ["website_id", "url"])

    def prune(self, website_id: int, keep_url: str | None) -> int:
        """Drop the page's earlier addresses (http:// before https://, a moved page...), or
        with None all of them: the site has no such page (any more)."""
        stmt = delete(GuestPostPage).where(
            GuestPostPage.website_id == website_id, GuestPostPage.url != keep_url
        )
        return self.s.execute(stmt).rowcount or 0

    def for_site(self, website_id: int) -> list[GuestPostPage]:
        stmt = select(GuestPostPage).where(GuestPostPage.website_id == website_id)
        return list(self.s.execute(stmt.execution_options(populate_existing=True)).scalars())


class LinkPolicyRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    def upsert(self, website_id: int, **fields: Any) -> int:
        _validate_columns(LinkPolicy, fields)
        if "stated_policy" in fields:
            fields["stated_policy"] = _enum_value(StatedPolicy, fields["stated_policy"])
        if "final_label" in fields:
            fields["final_label"] = _enum_value(FinalLabel, fields["final_label"])
        conf = fields.get("confidence")
        if conf is not None and not 0 <= conf <= 1:
            raise ValueError(f"confidence must be in [0, 1], got {conf}")
        fields.setdefault("classified_at", utcnow())
        values = {"website_id": website_id, **fields}
        return upsert(self.s, LinkPolicy, values, ["website_id"])

    def save_classification(self, website_id: int, **fields: Any) -> int:
        """Store a fresh automatic classification. A label set by hand stays in effect; if
        the new evidence clearly says something else, the site goes back to Review."""
        if "final_label" in fields:
            fields["auto_label"] = _enum_value(FinalLabel, fields["final_label"])
            fields["auto_confidence"] = fields.get("confidence", 0.0)
        existing = self.get(website_id)
        if existing is not None and existing.manual_label is not None:
            auto = fields.get("auto_label", existing.auto_label)
            fields["final_label"] = existing.manual_label
            fields["confidence"] = 1.0
            # "unknown" means no evidence, which contradicts nobody
            fields["needs_review"] = auto not in (existing.manual_label, None, "unknown")
        return self.upsert(website_id, **fields)

    def doubt(self, website_id: int, seen: FinalLabel | str) -> None:
        """A crawl that was cut short saw ``seen``. That is no new label, but if it says
        something else than the one we have, a person should look (unless one already did)."""
        seen, policy = _enum_value(FinalLabel, seen), self.get(website_id)
        if policy is None or policy.manual_label is not None:
            return
        if seen in (policy.final_label, FinalLabel.UNKNOWN.value):
            return
        policy.needs_review = True
        policy.weak_evidence = f"a later crawl, cut short, suggests {seen}"
        self.s.flush()

    def apply_review(
        self,
        website_id: int,
        label: FinalLabel | str,
        note: str | None = None,
        now: datetime | None = None,
        *,
        actor: str = "cli",
    ) -> None:
        """A human confirmed or overrode the label: it is now certain and leaves the queue."""
        from prospector.storage import audit

        before = self.get(website_id)
        if before is None:
            raise LookupError(f"website {website_id} has no link policy to review")
        old = {name: getattr(before, name) for name in self._LABEL_STATE}
        old["reviewed_at"] = before.reviewed_at.isoformat() if before.reviewed_at else None
        label = _enum_value(FinalLabel, label)
        values = {
            "final_label": label,
            "manual_label": label,
            "manual_by": actor[:100],
            "confidence": 1.0,
            "needs_review": False,
            "reviewed_at": now or utcnow(),
        }
        if note is not None:
            values["review_note"] = note.strip() or None
        self.s.execute(
            update(LinkPolicy).where(LinkPolicy.website_id == website_id).values(**values)
        )
        audit.record(
            self.s, actor, "label.set", "site", website_id, old=old, new={"label": label}, note=note
        )

    # what an undo has to put back
    _LABEL_STATE = (
        "final_label", "confidence", "needs_review", "review_note", "manual_label", "manual_by",
    )  # fmt: skip

    def undo_review(self, website_id: int, *, actor: str = "cli") -> bool:
        """Take back the last label decision for this site. False if there is none."""
        from prospector.storage import audit

        for entry in audit.for_target(self.s, "site", website_id):
            if entry.action == "label.undo":
                return False  # already taken back; clicking twice changes nothing
            if entry.action == "label.set":
                break
        else:
            return False
        values = {name: entry.old.get(name) for name in self._LABEL_STATE}
        when = entry.old.get("reviewed_at")
        values["reviewed_at"] = datetime.fromisoformat(when) if when else None
        self.s.execute(
            update(LinkPolicy).where(LinkPolicy.website_id == website_id).values(**values)
        )
        label = {"label": values["final_label"]}
        audit.record(self.s, actor, "label.undo", "site", website_id, old=entry.new, new=label)
        return True

    def get(self, website_id: int) -> LinkPolicy | None:
        stmt = select(LinkPolicy).where(LinkPolicy.website_id == website_id)
        return self.s.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()


class ContactRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    def upsert(
        self,
        website_id: int,
        type: ContactType | str,  # noqa: A002 - mirrors the column name
        value: str,
        source_url: str,
        found_at: datetime | None = None,
    ) -> int:
        """Re-finding a contact refreshes ``source_url`` and ``found_at``."""
        ctype = _enum_value(ContactType, type)
        value = value.strip()
        if ctype == ContactType.EMAIL:
            value = value.lower()
        if not value:
            raise ValueError("contact value is empty")
        if not source_url:
            raise ValueError("every contact needs a source_url")
        values = {
            "website_id": website_id,
            "type": ctype,
            "value": value,
            "source_url": source_url,
            "found_at": found_at or utcnow(),
        }
        return upsert(self.s, Contact, values, ["website_id", "type", "value"])

    def prune(self, website_id: int, keep: Iterable[tuple[str, str]]) -> int:
        """Delete the site's contacts that a complete crawl did not find again."""
        kept = {(str(t), v.strip().lower()) for t, v in keep}
        gone = [c for c in self.for_site(website_id) if (c.type, c.value.lower()) not in kept]
        for contact in gone:
            self.s.delete(contact)
        return len(gone)

    def count_older_than(self, cutoff: datetime) -> int:
        stmt = select(func.count()).select_from(Contact).where(Contact.found_at < cutoff)
        return self.s.execute(stmt).scalar_one()

    def purge_older_than(self, cutoff: datetime) -> int:
        """Delete contacts not (re)found since ``cutoff``: data retention."""
        return self.s.execute(delete(Contact).where(Contact.found_at < cutoff)).rowcount or 0

    def for_site(self, website_id: int) -> list[Contact]:
        stmt = select(Contact).where(Contact.website_id == website_id).order_by(Contact.id)
        return list(self.s.execute(stmt.execution_options(populate_existing=True)).scalars())


class SampleArticleRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    def upsert(self, website_id: int, url: str, **fields: Any) -> int:
        _validate_columns(SampleArticle, fields)
        values = {"website_id": website_id, "url": url, **fields}
        return upsert(self.s, SampleArticle, values, ["website_id", "url"])

    def prune(self, website_id: int, keep_urls: list[str]) -> int:
        """Drop articles from earlier crawls: the sample is what this crawl saw."""
        stmt = delete(SampleArticle).where(SampleArticle.website_id == website_id)
        if keep_urls:
            stmt = stmt.where(SampleArticle.url.not_in(keep_urls))
        return self.s.execute(stmt).rowcount or 0

    def for_site(self, website_id: int) -> list[SampleArticle]:
        stmt = select(SampleArticle).where(SampleArticle.website_id == website_id)
        return list(self.s.execute(stmt.execution_options(populate_existing=True)).scalars())


# ------------------------------------------------------------------- logs / search


class CrawlLogRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    def add(
        self,
        *,
        stage: str,
        status: str,
        website_id: int | None = None,
        run_id: str | None = None,
        url: str | None = None,
        http_status: int | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
    ) -> CrawlLog:
        values = {
            "website_id": website_id,
            "run_id": run_id,
            "stage": stage,
            "url": url,
            "status": status,
            "http_status": http_status,
            "error": error,
            "duration_ms": duration_ms,
        }
        row = CrawlLog(**clean_values(CrawlLog, values))
        self.s.add(row)
        self.s.flush()
        return row


class SearchQueryRepo:
    """Every paid search has a row *before* it is sent, so that two programs never pay for the
    same one, and so that a search without an answer still counts for the budget. It may have
    been charged, so it is not sent again in the same month either."""

    STALE = timedelta(minutes=30)  # an answer takes 5 minutes at most: the program is gone

    def __init__(self, session: Session) -> None:
        self.s = session

    def reserve(
        self, query: str, provider: str, pages: Iterable[int], budget: int,
        now: datetime | None = None, *, daily: int | None = None,
    ) -> Reservation:  # fmt: skip
        """Claim these pages of ``query``. Commit before sending anything."""
        now = now or utcnow()
        pages = list(pages)
        if self.s.get_bind().dialect.name == "postgresql":  # one at a time: the budget is shared
            self.s.execute(select(func.pg_advisory_xact_lock(727_001)))
        lost = False
        for page in pages:
            row = self._newest(query, provider, page, now)
            if row is None:
                continue
            if row.state == SearchState.SENT.value and now - row.run_at < self.STALE:
                return Reservation.TAKEN
            if row.state == SearchState.DONE.value:
                return Reservation.DONE
            row.state, lost = SearchState.NO_ANSWER.value, True
        self.s.flush()
        if lost:
            return Reservation.NO_ANSWER
        if self.count_this_cycle(provider, now=now) + len(pages) > budget:
            return Reservation.NO_BUDGET
        if daily is not None and self.count_today(provider, now=now) + len(pages) > daily:
            return Reservation.NO_BUDGET_TODAY
        for page in pages:
            self.s.add(
                SearchQuery(query=query, provider=provider, page=page, run_at=now,
                            state=SearchState.SENT.value, cycle=_cycle(now))
            )  # fmt: skip
        try:
            self.s.flush()
        except IntegrityError:  # somebody else was a moment faster
            self.s.rollback()
            return Reservation.TAKEN
        return Reservation.OK

    def release(self, query: str, provider: str, now: datetime, *, charged: bool = False) -> None:
        """What is still reserved was not needed, or (``charged``) perhaps paid for nothing."""
        mine = (
            SearchQuery.query == query,
            SearchQuery.provider == provider,
            SearchQuery.cycle == _cycle(now),
            SearchQuery.state == SearchState.SENT.value,
        )
        if charged:  # the row keeps its month, so the search is not sent again in it
            lost = {"state": SearchState.NO_ANSWER.value}
            self.s.execute(update(SearchQuery).where(*mine).values(**lost))
        else:
            self.s.execute(delete(SearchQuery).where(*mine))

    def record(
        self,
        query: str,
        provider: str,
        page: int,
        results_count: int,
        run_at: datetime | None = None,
        *,
        has_more: bool = False,
    ) -> SearchQuery:
        """An answered search: fills its reservation, if there is one."""
        at = run_at or utcnow()
        stmt = select(SearchQuery).where(
            SearchQuery.query == query, SearchQuery.provider == provider,
            SearchQuery.page == page, SearchQuery.cycle == _cycle(at),
        )  # fmt: skip
        row = self.s.execute(stmt).scalar_one_or_none()
        if row is None:
            row = SearchQuery(query=query, provider=provider, page=page, run_at=at)
            row.cycle = _cycle(at)
            self.s.add(row)
        row.results_count, row.has_more = results_count, has_more
        row.state = SearchState.DONE.value
        self.s.flush()
        return row

    def _newest(
        self, query: str, provider: str, page: int, now: datetime | None, *states: SearchState
    ) -> SearchQuery | None:
        stmt = select(SearchQuery).where(
            SearchQuery.query == query, SearchQuery.provider == provider,
            SearchQuery.page == page, SearchQuery.run_at >= month_start(now),
        )  # fmt: skip
        if states:
            stmt = stmt.where(SearchQuery.state.in_([s.value for s in states]))
        # a row that still blocks (has a cycle) before one that only counts
        stmt = stmt.order_by(SearchQuery.cycle.is_(None), SearchQuery.run_at.desc()).limit(1)
        return self.s.execute(stmt).scalar_one_or_none()

    def find_this_cycle(
        self, query: str, provider: str, page: int, now: datetime | None = None
    ) -> SearchQuery | None:
        """This exact request in the current cycle, if it was sent: answered, or never answered
        (``no_answer``) and perhaps charged. Either way it is not sent again."""
        return self._newest(query, provider, page, now, SearchState.DONE, SearchState.NO_ANSWER)

    def already_run_this_cycle(
        self, query: str, provider: str, page: int, now: datetime | None = None
    ) -> bool:
        return self.find_this_cycle(query, provider, page, now) is not None

    def count_this_cycle(self, provider: str | None = None, now: datetime | None = None) -> int:
        """Searches paid for, being sent now, or perhaps paid for (no answer)."""
        return self._count_since(month_start(now), provider)

    def count_today(self, provider: str | None = None, now: datetime | None = None) -> int:
        return self._count_since(day_start(now), provider)

    def _count_since(self, start: datetime, provider: str | None) -> int:
        stmt = select(func.count(SearchQuery.id)).where(SearchQuery.run_at >= start)
        if provider:
            stmt = stmt.where(SearchQuery.provider == provider)
        return self.s.execute(stmt).scalar_one()


class Reservation(Enum):
    OK = "send it"
    DONE = "answered already this month"
    NO_ANSWER = "sent already this month, but never answered"
    TAKEN = "somebody else is sending it"
    NO_BUDGET = "the monthly budget is used up"
    NO_BUDGET_TODAY = "the daily budget is used up"


def _cycle(at: datetime) -> str:
    return f"{at:%Y-%m}"


# ---------------------------------------------------------------------- bundle


class Repos:
    """All repositories bound to one session (one transaction)."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.websites = WebsiteRepo(session)
        self.guest_post_pages = GuestPostPageRepo(session)
        self.link_policies = LinkPolicyRepo(session)
        self.contacts = ContactRepo(session)
        self.sample_articles = SampleArticleRepo(session)
        self.crawl_log = CrawlLogRepo(session)
        self.search_queries = SearchQueryRepo(session)
