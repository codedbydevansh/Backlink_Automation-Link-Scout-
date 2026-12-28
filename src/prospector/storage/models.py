"""SQLAlchemy 2.0 models.

Enumerations are plain strings guarded by CHECK constraints, so the schema works the same
on PostgreSQL and SQLite and adding a value is a one-line migration.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator):
    """Timezone-aware datetime. SQLite drops tzinfo; this puts UTC back on read."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value


# --------------------------------------------------------------------------- enums


class SiteStatus(StrEnum):
    NEW = "new"
    CRAWLED = "crawled"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class Pricing(StrEnum):
    FREE = "free"
    PAID = "paid"
    SPONSORED = "sponsored"
    NOT_STATED = "not_stated"


class SearchState(StrEnum):
    SENT = "sent"  # reserved before the request goes out
    DONE = "done"
    NO_ANSWER = "no_answer"  # sent, never answered: it may have been charged


class StatedPolicy(StrEnum):
    DOFOLLOW = "dofollow"
    NOFOLLOW = "nofollow"
    MIXED = "mixed"  # bio and article differ, or the page contradicts itself
    SPONSORED = "sponsored"
    UGC = "ugc"
    NOT_MENTIONED = "not_mentioned"


class FinalLabel(StrEnum):
    DOFOLLOW = "dofollow"
    NOFOLLOW = "nofollow"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class ContactType(StrEnum):
    EMAIL = "email"
    FORM = "form"
    SOCIAL = "social"
    EDITOR = "editor"


def _check_in(column: str, enum: type[StrEnum], name: str) -> CheckConstraint:
    values = ", ".join(f"'{v.value}'" for v in enum)
    return CheckConstraint(f"{column} IN ({values})", name=name)


# ---------------------------------------------------------------------------- base

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


_FK = {"ondelete": "CASCADE"}


# -------------------------------------------------------------------------- tables


class Website(Base):
    __tablename__ = "websites"
    __table_args__ = (_check_in("status", SiteStatus, "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    domain: Mapped[str] = mapped_column(String(253), unique=True, nullable=False)
    site_name: Mapped[str | None] = mapped_column(String(300))
    niche: Mapped[str | None] = mapped_column(String(100), index=True)
    language: Mapped[str | None] = mapped_column(String(20))
    country: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=SiteStatus.NEW.value, index=True
    )
    skip_reason: Mapped[str | None] = mapped_column(Text)
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    last_crawled: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    http_status: Mapped[int | None] = mapped_column(Integer)
    # the page that a search or a seed list named; crawled first when looking for guidelines
    found_url: Mapped[str | None] = mapped_column(Text)
    # taken out by hand: never crawled again and hidden from lists unless asked for
    excluded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # what the site is about (extractors/categories.py); None = its texts do not tell
    category: Mapped[str | None] = mapped_column(String(40), index=True)
    category_by_hand: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    shortlisted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    guest_post_pages: Mapped[list[GuestPostPage]] = relationship(
        back_populates="website", cascade="all, delete-orphan", passive_deletes=True
    )
    link_policy: Mapped[LinkPolicy | None] = relationship(
        back_populates="website", cascade="all, delete-orphan", passive_deletes=True
    )
    contacts: Mapped[list[Contact]] = relationship(
        back_populates="website", cascade="all, delete-orphan", passive_deletes=True
    )
    sample_articles: Mapped[list[SampleArticle]] = relationship(
        back_populates="website", cascade="all, delete-orphan", passive_deletes=True
    )


class SiteNumbers(Base):
    """What outside sources say about a site (site_numbers.py). NULL: no data there."""

    __tablename__ = "site_numbers"

    website_id: Mapped[int] = mapped_column(ForeignKey("websites.id", **_FK), primary_key=True)
    traffic: Mapped[int | None] = mapped_column(BigInteger)  # estimated visits from Google a month
    keywords: Mapped[int | None] = mapped_column(BigInteger)  # result pages that show the site
    backlinks: Mapped[int | None] = mapped_column(BigInteger)
    linking_sites: Mapped[int | None] = mapped_column(BigInteger)
    link_rank: Mapped[int | None] = mapped_column(Integer)  # DataForSEO, 0-100; not Ahrefs' DR
    spam_score: Mapped[int | None] = mapped_column(Integer)  # 0-100, low is good
    checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # all six are there
    # kind of number -> when it was bought; checked_at is the oldest of them
    asked: Mapped[dict[str, str] | None] = mapped_column(JSON(none_as_null=True))
    registered_on: Mapped[date | None] = mapped_column(Date)
    age_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class NumbersRequest(Base):
    """Somebody approved to buy numbers for these sites, up to ``limit_usd``. Used once."""

    __tablename__ = "numbers_requests"
    __table_args__ = (
        CheckConstraint(
            "state IN ('waiting', 'queued', 'running', 'done', 'failed')", name="state"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # waiting: until this run is completed; None: asked for the whole marketplace
    run_id: Mapped[str | None] = mapped_column(ForeignKey("crawl_runs.run_id", **_FK), index=True)
    site_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False)
    limit_usd: Mapped[float] = mapped_column(Float, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    requested_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class GuestPostPage(Base):
    __tablename__ = "guest_post_pages"
    __table_args__ = (
        UniqueConstraint("website_id", "url"),
        _check_in("pricing", Pricing, "pricing"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    website_id: Mapped[int] = mapped_column(ForeignKey("websites.id", **_FK), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    guidelines_summary: Mapped[str | None] = mapped_column(Text)
    accepted_topics: Mapped[list[str] | None] = mapped_column(JSON)
    word_count_rule: Mapped[str | None] = mapped_column(String(200))
    pricing: Mapped[str] = mapped_column(
        String(20), nullable=False, default=Pricing.NOT_STATED.value
    )
    pricing_source_text: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    website: Mapped[Website] = relationship(back_populates="guest_post_pages")


class LinkPolicy(Base):
    __tablename__ = "link_policies"
    __table_args__ = (
        _check_in("stated_policy", StatedPolicy, "stated_policy"),
        _check_in("final_label", FinalLabel, "final_label"),
        _check_in("auto_label", FinalLabel, "auto_label"),
        _check_in("manual_label", FinalLabel, "manual_label"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    website_id: Mapped[int] = mapped_column(
        ForeignKey("websites.id", **_FK), unique=True, nullable=False
    )
    stated_policy: Mapped[str] = mapped_column(
        String(20), nullable=False, default=StatedPolicy.NOT_MENTIONED.value
    )
    stated_evidence: Mapped[str | None] = mapped_column(Text)
    stated_source_url: Mapped[str | None] = mapped_column(Text)  # page with that sentence
    observed_dofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    observed_nofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    observed_ratio: Mapped[float | None] = mapped_column(Float)
    # guest articles these links come from; other articles prove nothing
    guest_articles: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # the same links, author bio and article text apart
    bio_dofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    bio_nofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    body_dofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    body_nofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    newest_article: Mapped[datetime | None] = mapped_column(UTCDateTime)  # of those counted
    weak_evidence: Mapped[str | None] = mapped_column(String(60))  # why it counts less
    # observed_* count each external domain once per article; raw_* count every link
    raw_dofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    raw_nofollow: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    final_label: Mapped[str] = mapped_column(
        String(20), nullable=False, default=FinalLabel.UNKNOWN.value, index=True
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    review_note: Mapped[str | None] = mapped_column(Text)
    # set by `prospector review`: the label is then a human decision and re-crawls keep it
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # What the classifier says and what a person decided are kept apart. ``final_label`` is
    # the one in effect: manual_label if set, else auto_label.
    auto_label: Mapped[str | None] = mapped_column(String(20))
    auto_confidence: Mapped[float | None] = mapped_column(Float)
    manual_label: Mapped[str | None] = mapped_column(String(20))
    manual_by: Mapped[str | None] = mapped_column(String(100))
    classified_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    website: Mapped[Website] = relationship(back_populates="link_policy")


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("website_id", "type", "value"),
        _check_in("type", ContactType, "type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    website_id: Mapped[int] = mapped_column(ForeignKey("websites.id", **_FK), nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    value: Mapped[str] = mapped_column(String(500), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    found_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    website: Mapped[Website] = relationship(back_populates="contacts")


class SampleArticle(Base):
    __tablename__ = "sample_articles"
    __table_args__ = (UniqueConstraint("website_id", "url"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    website_id: Mapped[int] = mapped_column(ForeignKey("websites.id", **_FK), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    outbound_links: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dofollow_links: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    nofollow_links: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # the same links, each external domain counted once: what the classifier uses
    dofollow_domains: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    nofollow_domains: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # every outbound link: [{"url", "rel": [...], "anchor", "zone"}]; zone lets the
    # classifier count only links in the article body
    links: Mapped[list[dict] | None] = mapped_column(JSON)
    # why this counts as a guest article (extractors/guest_signs.py); NULL: it does not count
    guest_sign: Mapped[str | None] = mapped_column(String(30))
    noindex: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    website: Mapped[Website] = relationship(back_populates="sample_articles")


class CrawlLog(Base):
    __tablename__ = "crawl_log"
    __table_args__ = (Index("ix_crawl_log_run", "run_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    website_id: Mapped[int | None] = mapped_column(ForeignKey("websites.id", **_FK), index=True)
    run_id: Mapped[str | None] = mapped_column(String(64), index=True)
    stage: Mapped[str] = mapped_column(String(50), nullable=False)
    url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class AuditLog(Base):
    """Every change a person or a schedule made: who, when, what, old and new value."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_target", "target_type", "target_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    target_type: Mapped[str] = mapped_column(String(20), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    old: Mapped[dict | None] = mapped_column(JSON)
    new: Mapped[dict | None] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(Text)


class AppSetting(Base):
    """Settings changed in the dashboard. ``config`` holds the differences to config.yaml."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class SavedView(Base):
    """A named filter of the Sites list; ``query`` is its URL query string."""

    __tablename__ = "saved_views"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class WorkerHeartbeat(Base):
    """Last sign of life of every worker. Redis forgets a dead worker; this does not."""

    __tablename__ = "worker_heartbeats"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    hostname: Mapped[str | None] = mapped_column(String(255))
    seen_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    current_domain: Mapped[str | None] = mapped_column(String(253))


class RunStatus(StrEnum):
    QUEUED = "queued"  # requested, no worker has started it yet
    RUNNING = "running"
    PAUSING = "pausing"  # workers finish their current site
    PAUSED = "paused"
    STOPPING = "stopping"  # workers stop after their current page
    STOPPED = "stopped"
    COMPLETED = "completed"
    FAILED = "failed"  # e.g. no worker left; can be resumed


# At most one run may be in one of these states (partial unique index on crawl_runs)
ACTIVE_RUN_STATES = (
    RunStatus.QUEUED.value,
    RunStatus.RUNNING.value,
    RunStatus.PAUSING.value,
    RunStatus.PAUSED.value,
    RunStatus.STOPPING.value,
)


class RunPhase(StrEnum):
    DISCOVERY = "discovery"  # searching; found sites are already crawled meanwhile
    CRAWL = "crawl"


class ItemState(StrEnum):
    PENDING = "pending"  # enqueued, not started
    RUNNING = "running"  # a worker is on it
    RETRYING = "retrying"  # failed, scheduled for another attempt
    DONE = "done"
    DEAD = "dead"  # gave up; see dead_letters
    STOPPED = "stopped"  # the run was stopped first; the site waits for the next run


UNFINISHED_STATES = (ItemState.PENDING.value, ItemState.RUNNING.value, ItemState.RETRYING.value)


class CrawlRun(Base):
    """One `prospector run`. Its items are the checkpoint for `run --resume`."""

    __tablename__ = "crawl_runs"
    __table_args__ = (
        _check_in("status", RunStatus, "status"),
        _check_in("phase", RunPhase, "phase"),
        Index(
            "uq_crawl_runs_one_active",
            text("(1)"),
            unique=True,
            postgresql_where=text(f"status IN {ACTIVE_RUN_STATES!r}"),
            sqlite_where=text(f"status IN {ACTIVE_RUN_STATES!r}"),
        ),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=RunStatus.RUNNING.value)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # hard cap on pages per site for this run (smoke test); null = crawl.max_pages_per_site
    max_pages: Mapped[int | None] = mapped_column(Integer)
    # keep a copy of every fetched page, to check the extracted facts by hand
    save_pages: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    phase: Mapped[str] = mapped_column(String(20), nullable=False, default=RunPhase.CRAWL.value)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="cli")
    requested_by: Mapped[str | None] = mapped_column(String(100))
    niches: Mapped[list[str] | None] = mapped_column(JSON)
    pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # per query; 0 = none
    site_limit: Mapped[int | None] = mapped_column(Integer)
    searches_planned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    searches_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    message: Mapped[str | None] = mapped_column(Text)  # why it stopped, or what was left out
    state_changed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class RunItem(Base):
    __tablename__ = "run_items"
    __table_args__ = (
        UniqueConstraint("run_id", "website_id"),
        _check_in("state", ItemState, "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("crawl_runs.run_id", **_FK), nullable=False, index=True
    )
    website_id: Mapped[int] = mapped_column(ForeignKey("websites.id", **_FK), nullable=False)
    state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ItemState.PENDING.value, index=True
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # how this run ended for the site: crawled, skipped or failed (a later run may differ)
    outcome: Mapped[str | None] = mapped_column(String(20))
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow
    )


class DeadLetter(Base):
    """Domains that failed max_retries times. `prospector retry-failed` re-queues them."""

    __tablename__ = "dead_letters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    website_id: Mapped[int] = mapped_column(
        ForeignKey("websites.id", **_FK), unique=True, nullable=False
    )
    run_id: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str] = mapped_column(Text, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class SearchQuery(Base):
    __tablename__ = "search_queries"
    __table_args__ = (
        Index("ix_search_queries_lookup", "query", "provider", "page", "run_at"),
        # one paid search per month, whoever asks; the database itself refuses a second one
        Index("uq_search_queries_cycle", "provider", "cycle", "page", "query", unique=True),
        _check_in("state", SearchState, "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    page: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    results_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    has_more: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    run_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    state: Mapped[str] = mapped_column(String(10), nullable=False, default=SearchState.DONE.value)
    # month in which this row blocks the same search; NULL only in rows of older versions
    cycle: Mapped[str | None] = mapped_column(String(7))
