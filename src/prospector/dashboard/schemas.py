"""What the API sends and accepts. The frontend's TypeScript types are generated from these."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Label = Literal["dofollow", "nofollow", "mixed", "unknown"]
RunState = Literal[
    "queued", "running", "pausing", "paused", "stopping", "stopped", "completed", "failed"
]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- sites


class SiteRow(BaseModel):
    id: int
    domain: str
    site_name: str | None
    niche: str | None
    status: str
    reason: str | None
    label: Label | None
    confidence: float | None
    manual: bool
    needs_review: bool
    pricing: str | None
    contacts: list[str]
    last_crawled: datetime | None
    excluded: bool
    category: str | None
    shortlisted: bool
    link_rank: int | None  # these three: None if never asked, or no data
    traffic: int | None
    spam_score: int | None


class SitePage(BaseModel):
    total: int
    offset: int
    rows: list[SiteRow]


class NumbersOut(BaseModel):
    """From outside sources; None: that source has no data about the site."""

    traffic: int | None
    keywords: int | None
    backlinks: int | None
    linking_sites: int | None
    link_rank: int | None
    spam_score: int | None
    checked_at: datetime | None  # None: never asked
    registered_on: date | None
    age_checked_at: datetime | None


class MarketSite(SiteRow):
    """A site that takes guest posts, with what somebody needs to choose it."""

    language: str | None
    country: str | None
    first_seen: datetime
    guide_url: str
    pricing_text: str | None  # the sentence of the page that states the price
    word_count: str | None
    topics: list[str]
    emails: int
    sample_url: str | None  # the newest guest article that was read
    sample_title: str | None
    numbers: NumbersOut | None


class MarketPage(BaseModel):
    total: int
    offset: int
    rows: list[MarketSite]


class Facets(BaseModel):
    niche: dict[str, int]
    category: dict[str, int]
    language: dict[str, int]
    label: dict[str, int]
    status: dict[str, int]
    pricing: dict[str, int]


class ArticleLink(BaseModel):
    url: str
    anchor: str
    rel: list[str]
    followed: bool
    redirect: bool  # goes through the site itself (/go/...): not counted


class Article(BaseModel):
    url: str
    title: str | None
    published_at: datetime | None
    noindex: bool
    guest_sign: str | None  # why it counts as a guest article; without one it does not count
    followed: int
    not_followed: int
    links: list[ArticleLink]  # only those that count: article body and author box


class ContactOut(BaseModel):
    type: str
    value: str
    source_url: str


class Guidelines(BaseModel):
    url: str
    summary: str | None
    topics: list[str]
    word_count: str | None
    pricing: str
    pricing_text: str | None


class Crawl(BaseModel):
    run_id: str
    at: datetime
    outcome: str | None
    pages: int
    error: str | None


class Change(BaseModel):
    at: datetime
    actor: str
    action: str
    old: dict[str, Any] | None
    new: dict[str, Any] | None
    note: str | None


class Policy(BaseModel):
    label: Label
    confidence: float
    reason: str
    needs_review: bool
    why_doubtful: str | None
    auto_label: Label | None
    auto_confidence: float | None
    manual_label: Label | None
    manual_by: str | None
    reviewed_at: datetime | None
    note: str | None
    stated: str
    sentence: str | None
    sentence_url: str | None
    followed_sites: int
    not_followed_sites: int
    bio_followed: int
    bio_total: int
    article_followed: int
    article_total: int
    newest_article: datetime | None


class SiteDetail(BaseModel):
    site: SiteRow
    language: str | None
    country: str | None
    first_seen: datetime
    policy: Policy | None
    articles: list[Article]
    guidelines: Guidelines | None
    contacts: list[ContactOut]
    history: list[Crawl]
    changes: list[Change]
    can_undo: bool
    numbers: NumbersOut | None


class ReviewQueue(BaseModel):
    total: int
    sites: list[SiteDetail]


class FilterIn(_In):
    """The same fields as the query string of GET /api/sites."""

    q: str = Field("", max_length=200)
    niche: list[str] = []
    category: list[str] = []
    language: list[str] = []
    label: list[str] = []
    status: list[str] = []
    pricing: list[str] = []
    has: list[Literal["email", "form", "guidelines"]] = []
    min_confidence: float | None = Field(None, ge=0, le=1)
    stage: str | None = None
    review: bool = False
    run_id: str | None = None
    excluded: bool = False
    shortlisted: bool = False
    min_traffic: int | None = Field(None, ge=0, le=10**12)
    min_rank: int | None = Field(None, ge=0, le=100)
    max_spam: int | None = Field(None, ge=0, le=100)


class Selection(_In):
    """Either chosen rows, or everything a filter matches."""

    ids: list[int] | None = Field(None, max_length=100_000)
    filter: FilterIn | None = None
    without: list[int] = Field([], max_length=100_000)  # taken out of the filter again


class BulkIn(_In):
    action: Literal[
        "recrawl", "set_niche", "set_category", "exclude", "include", "shortlist", "unshortlist"
    ]
    selection: Selection
    niche: str | None = Field(None, max_length=100)
    category: str | None = Field(None, max_length=40)  # one of GET /api/market/categories


class BulkOut(BaseModel):
    changed: int
    run_id: str | None = None


class LabelIn(_In):
    label: Label
    note: str | None = Field(None, max_length=1000)


# ---------------------------------------------------------------------------- runs


class RunOut(BaseModel):
    run_id: str
    status: RunState
    phase: str
    source: str
    requested_by: str | None
    niches: list[str]
    pages: int
    site_limit: int | None
    searches_planned: int
    searches_used: int
    cost_usd: float
    message: str | None
    started_at: datetime
    finished_at: datetime | None
    seconds: int
    total: int
    finished: int
    crawled: int
    skipped: int
    failed: int
    crawling: list[str]
    can_pause: bool
    can_resume: bool
    can_stop: bool


class RunList(BaseModel):
    total: int
    runs: list[RunOut]


class CauseOut(BaseModel):
    key: str
    label: str
    temporary: bool
    count: int
    sites: list[str]  # a few examples


class RunDetail(BaseModel):
    run: RunOut
    failures: list[CauseOut]
    skipped: list[CauseOut]
    retryable: int


class LogLine(BaseModel):
    id: int
    at: datetime
    level: Literal["info", "warning", "error"]
    site: str | None
    text: str
    url: str | None


class LogPage(BaseModel):
    lines: list[LogLine]
    more: bool  # there are older lines


class RunIn(_In):
    niches: list[str] = Field(min_length=1, max_length=50)
    pages: int = Field(ge=0, le=10)
    site_limit: int | None = Field(None, ge=1, le=100_000)


class Estimate(BaseModel):
    searches: int
    already_run: int
    budget_left: int
    account_left: int | None
    cost_usd: float | None
    waiting_sites: int
    blocked: str | None


# ------------------------------------------------------------------------ overview


class WorkerOut(BaseModel):
    name: str
    online: bool
    seen_at: datetime
    domain: str | None


class Attention(BaseModel):
    kind: Literal["review", "failures", "searches", "workers", "run"]
    text: str
    href: str
    action: str
    level: Literal["warning", "error"]


class NicheLabels(BaseModel):
    niche: str
    dofollow: int
    mixed: int
    nofollow: int
    unknown: int
    total: int


class SearchStatus(BaseModel):
    provider: str
    configured: bool
    left: int | None  # how many searches the account can still pay for
    budget_left: int
    checked_at: datetime | None


class Overview(BaseModel):
    demo: bool
    at: datetime
    run: RunOut | None  # the active run, else the last one
    active: bool
    pipeline: dict[str, int]
    attention: list[Attention]
    results: list[NicheLabels]
    review: int
    workers: list[WorkerOut]
    search: SearchStatus
    last_log_id: int


# ------------------------------------------------------------------------ settings


class ConfigOut(BaseModel):
    niches: list[str]
    footprints: list[str]
    blocklist: list[str]
    search: dict[str, Any]
    crawl: dict[str, Any]
    schedule: dict[str, Any]


class KeyStatus(BaseModel):
    name: str
    configured: bool
    note: str


class SettingsOut(BaseModel):
    name: str
    config: ConfigOut
    defaults: ConfigOut  # config.yaml, without the changes made here
    changed: list[str]  # e.g. "crawl.max_retries"
    keys: list[KeyStatus]
    provider: str


class SettingsIn(_In):
    name: str | None = Field(None, min_length=1, max_length=100)
    changes: dict[str, Any] = {}


class SeedPreview(BaseModel):
    total: int
    new: int
    known: int
    blocked: int
    invalid: int
    duplicates: int
    sample: list[dict[str, str]]
    run_id: str | None = None  # the run that crawls the new sites
    crawling: int = 0
    numbers_usd: float | None = None  # most that numbers for the new sites cost; None: no source


class NumbersStatus(BaseModel):
    """Traffic, backlinks and spam score, for a run or the whole marketplace."""

    available: bool
    sites: int  # without numbers, or with old ones
    cost_usd: float
    working: bool
    waiting_usd: float | None  # approved, starts when the run is completed
    message: str | None  # how the last request ended
    spent_usd: float
    failed: bool


class NumbersIn(_In):
    run_id: str | None = Field(None, max_length=64)
    max_cost_usd: float = Field(ge=0, le=25)  # the price that was shown


class ViewIn(_In):
    name: str = Field(min_length=1, max_length=80)
    query: str = Field(max_length=2000)


class ViewOut(BaseModel):
    id: int
    name: str
    query: str


class Session(BaseModel):
    login_required: bool
    logged_in: bool
    demo: bool


class LoginIn(_In):
    password: str = Field(max_length=500)


class Problem(BaseModel):
    detail: str
