"""Discovery: search queries + seed lists -> ``websites`` rows with status ``new``.

Money guards:
- a (query, provider, page) already run this calendar month is never paid for again;
- no request is sent once this month's request count reaches ``search.monthly_budget``, or
  once the account itself has no searches left;
- a request is reserved in the database before it is sent, so two programs never pay for the
  same one, and one that is never answered still counts, because it may have been billed;
- the answer is recorded together with the sites it found, in one committed transaction, so
  neither a crash nor an exhausted quota loses results that were billed.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

import structlog
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig
from prospector.crawler.page_finder import names_guidelines
from prospector.discovery.blocklist import Blocklist
from prospector.discovery.providers.base import (
    FatalProviderError,
    NoAnswerError,
    SearchPage,
    SearchProvider,
    SearchProviderError,
)
from prospector.discovery.query_builder import QuerySpec, build_queries
from prospector.discovery.seeds import Seed
from prospector.domain_utils import try_normalise_domain
from prospector.storage.db import session_scope
from prospector.storage.models import SearchState, SiteStatus, utcnow
from prospector.storage.repositories import Repos, Reservation

log = structlog.get_logger(__name__)

# robots.txt, their terms or a 401/403 ruled these out: never queued again automatically
RULED_OUT = {SiteStatus.SKIPPED.value, SiteStatus.BLOCKED.value}


_TRACKING = re.compile(r"(utm_\w+|srsltid|gclid|fbclid)=", re.I)


def _keep_going() -> bool:
    return False


def _nothing(_report: DiscoveryReport, _domains: list[str]) -> None:
    return None


@dataclass(frozen=True)
class Candidate:
    value: str
    niche: str | None
    source: str

    @property
    def page(self) -> str | None:
        """The exact page, if the value names one and not only a site."""
        parts = urlsplit(self.value)
        if parts.scheme not in ("http", "https") or not parts.path.strip("/"):
            return None
        query = "&".join(q for q in parts.query.split("&") if not _TRACKING.match(q))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


@dataclass(frozen=True)
class SearchPlan:
    """What a discovery run may cost, before anything is sent."""

    queries: int
    max_pages: int
    already_run: int  # pages of these queries already paid for this month
    budget_left: int
    account_left: int | None  # None: unknown
    cost_usd: float | None = None  # most it can cost, for providers with a price per search
    today_left: int | None = None  # None: there is no daily limit

    @property
    def planned(self) -> int:
        """Most searches this run could need if nothing stopped it."""
        return self.queries * self.max_pages - self.already_run

    @property
    def limit(self) -> int:
        """Most searches this run will really send."""
        limits = [self.planned, self.budget_left, self.account_left, self.today_left]
        return max(0, min(n for n in limits if n is not None))

    def lines(self) -> list[str]:
        account = "unknown" if self.account_left is None else self.account_left
        cost = [] if self.cost_usd is None else [f"estimated cost:      up to ${self.cost_usd:.3f}"]
        today = "" if self.today_left is None else f"today's limit left {self.today_left}, "
        return [
            f"planned searches:    up to {self.planned} ({self.queries} queries x "
            f"{self.max_pages} pages, {self.already_run} already run this month)",
            f"searches allowed:    {self.limit} (monthly budget left {self.budget_left}, "
            f"{today}account has left: {account})",
            *cost,
        ]


@dataclass
class DiscoveryReport:
    queries_planned: int = 0
    requests_sent: int = 0  # paid searches: pages, not HTTP requests
    cost_usd: float = 0.0
    requests_cached: int = 0
    requests_unanswered: int = 0  # sent earlier this month, never answered: not sent again
    provider_errors: int = 0
    budget_exhausted: bool = False
    out_of: str | None = None  # which limit ended the searches
    budget_used: int = 0
    budget_limit: int = 0
    results_seen: int = 0
    seeds_seen: int = 0
    invalid: int = 0
    duplicates: int = 0
    blocked: int = 0
    recently_crawled: int = 0
    ruled_out: int = 0
    interrupted: bool = False  # should_stop said so
    new_sites: int = 0
    requeued_sites: int = 0
    already_queued: int = 0
    errors: list[str] = field(default_factory=list)

    def summary_lines(self) -> list[str]:
        return [
            f"queries planned:     {self.queries_planned}",
            f"requests sent:       {self.requests_sent} "
            f"(skipped, already run this month: {self.requests_cached})",
            f"budget this month:   {self.budget_used}/{self.budget_limit}"
            + ("  (EXHAUSTED)" if self.budget_exhausted else ""),
            *([f"stopped early:       {self.out_of} is used up"] if self.out_of else []),
            *(
                [
                    f"never answered:      {self.requests_unanswered} (sent earlier this month, "
                    "maybe charged: not sent again)"
                ]
                if self.requests_unanswered
                else []
            ),
            *([f"cost of this run:    ${self.cost_usd:.4f}"] if self.cost_usd else []),
            f"search results:      {self.results_seen}   seeds: {self.seeds_seen}",
            f"dropped:             invalid {self.invalid}, blocklisted {self.blocked}, "
            f"duplicates {self.duplicates}, crawled recently {self.recently_crawled}, "
            f"skipped before {self.ruled_out}",
            f"websites:            new {self.new_sites}, re-queued {self.requeued_sites}, "
            f"already new {self.already_queued}",
            f"provider errors:     {self.provider_errors}",
        ]


class DiscoveryService:
    def __init__(
        self,
        config: AppConfig,
        session_factory: sessionmaker[Session],
        provider: SearchProvider,
        *,
        run_id: str | None = None,
        clock: Callable[[], datetime] = utcnow,
        should_stop: Callable[[], bool] = _keep_going,
        on_page: Callable[[DiscoveryReport, list[str]], None] = _nothing,
    ) -> None:
        """``should_stop`` is asked before every paid request. ``on_page`` gets the report so
        far and the domains that are waiting to be crawled after each stored result page."""
        self.should_stop = should_stop
        self.on_page = on_page
        self.config = config
        self.factory = session_factory
        self.provider = provider
        self.run_id = run_id
        self.clock = clock
        self.blocklist = Blocklist(config.blocklist)
        self._seen: set[str] = set()  # domains handled in this run

    # ------------------------------------------------------------------- run

    def queries(self, niche: str | None = None) -> list[QuerySpec]:
        niches = [niche] if niche else self.config.niches
        return build_queries(niches, self.config.footprints, self.config.search.query_variants)

    async def plan(self, niche: str | None = None) -> SearchPlan:
        """Costs nothing: asks the database and the provider's free account endpoint."""
        queries = self.queries(niche)
        search = self.config.search
        with session_scope(self.factory) as s:
            repo = Repos(s).search_queries
            now, provider = self.clock(), self.provider.name
            used = repo.count_this_cycle(provider, now=now)
            today = repo.count_today(provider, now=now)
            done = {q.query: self._pages_done(repo, q.query, now) for q in queries}
        daily = search.daily_budget
        today_left = None if daily is None else max(0, daily - today)
        return SearchPlan(
            queries=len(queries),
            max_pages=search.max_pages,
            already_run=sum(done.values()),
            budget_left=max(0, search.monthly_budget - used),
            account_left=await self._account_left(),
            cost_usd=self._cost({q: search.max_pages - n for q, n in done.items()}, today_left),
            today_left=today_left,
        )

    def _cost(self, missing: dict[str, int], today_left: int | None) -> float | None:
        """Most that the ``missing`` pages of each query can cost today."""
        total, step = 0.0, self.provider.pages_per_request
        for query, pages in missing.items():
            if not pages:
                continue
            price, fit = self.provider.estimate_cost(query), pages
            if price is None:
                return None
            if today_left is not None:
                fit = min(pages, today_left // step * step)
                today_left -= fit
            total += price * fit / pages
        return total

    async def _account_left(self) -> int | None:
        try:
            return await self.provider.remaining_searches()
        except FatalProviderError:
            raise
        except SearchProviderError as exc:  # the monthly budget still applies
            log.warning("discovery.account_check_failed", error=str(exc))
            return None

    def _pages_done(self, repo, query: str, now: datetime) -> int:
        """Pages of ``query`` that need no new search: run already, or past the last page."""
        for page in range(1, self.config.search.max_pages + 1):
            row = repo.find_this_cycle(query, self.provider.name, page, now=now)
            if row is None:
                return page - 1
            if not row.has_more:
                break
        return self.config.search.max_pages

    async def run(
        self,
        niche: str | None = None,
        seeds: Iterable[Seed] = (),
        plan: SearchPlan | None = None,
    ) -> DiscoveryReport:
        plan = plan or await self.plan(niche)
        log.info("discovery.planned", planned=plan.planned, allowed=plan.limit)
        queries = self.queries(niche)
        report = DiscoveryReport(
            queries_planned=len(queries), budget_limit=self.config.search.monthly_budget
        )

        candidates = [Candidate(s.value, s.niche or niche, s.source) for s in seeds]
        report.seeds_seen = len(candidates)
        with session_scope(self.factory) as s:
            waiting = self._store(s, candidates, report)
        if waiting:
            self.on_page(report, waiting)
        await self._search(queries, report, plan)

        with session_scope(self.factory) as s:
            report.budget_used = Repos(s).search_queries.count_this_cycle(
                self.provider.name, now=self.clock()
            )
        log.info("discovery.finished", run_id=self.run_id, **_public(report))
        return report

    # ---------------------------------------------------------------- search

    async def _search(
        self, queries: list[QuerySpec], report: DiscoveryReport, plan: SearchPlan
    ) -> None:
        provider = self.provider.name
        budget, daily = self.config.search.monthly_budget, self.config.search.daily_budget
        step = self.provider.pages_per_request  # one request may bill several pages

        for spec in queries:
            for page in range(1, self.config.search.max_pages + 1, step):
                now = self.clock()
                with session_scope(self.factory) as s:
                    cached = Repos(s).search_queries.find_this_cycle(
                        spec.query, provider, page, now=now
                    )
                if cached is not None and cached.state == SearchState.NO_ANSWER.value:
                    report.requests_unanswered += 1
                    break
                if cached is not None:
                    report.requests_cached += 1
                    if not cached.has_more:
                        break  # that run reached the last page
                    continue
                if plan.account_left is not None and (
                    report.requests_sent + step > plan.account_left
                ):
                    self._out_of_budget(report, "the account's balance")
                    return
                if self.should_stop():
                    report.interrupted = True
                    return
                with session_scope(self.factory) as s:
                    claim = Repos(s).search_queries.reserve(
                        spec.query, provider, range(page, page + step), budget, now=now, daily=daily
                    )
                if claim is Reservation.NO_BUDGET:
                    self._out_of_budget(report, "the monthly budget")
                    return
                if claim is Reservation.NO_BUDGET_TODAY:
                    self._out_of_budget(report, f"today's limit of {daily} searches")
                    return
                if claim is Reservation.NO_ANSWER:
                    report.requests_unanswered += 1
                    break
                if claim is not Reservation.OK:  # another program is at it
                    report.requests_cached += 1
                    break
                if not await self._send(spec, page, now, report):
                    break

    def _out_of_budget(self, report: DiscoveryReport, out_of: str) -> None:
        report.budget_exhausted, report.out_of = True, out_of
        log.warning(
            "discovery.budget_exhausted",
            budget=self.config.search.monthly_budget,
            daily_budget=self.config.search.daily_budget,
            out_of=out_of,
        )

    async def _send(
        self, spec: QuerySpec, page: int, now: datetime, report: DiscoveryReport
    ) -> bool:
        """Send one reserved search. True if there may be more pages."""
        started = time.monotonic()
        try:
            result = await self.provider.search(spec.query, page)
        except SearchProviderError as exc:
            lost = isinstance(exc, NoAnswerError)
            self._release(spec, now, charged=lost)
            if lost:  # count what it may have cost
                report.requests_sent += self.provider.pages_per_request
                report.cost_usd += self.provider.estimate_cost(spec.query) or 0
            if isinstance(exc, FatalProviderError):
                raise
            report.provider_errors += 1
            note = ". It may have been charged, so it is not sent again this month" if lost else ""
            report.errors.append(f"{spec.query} (page {page}): {exc}{note}")
            self._log_search(spec, page, "error", started, error=str(exc))
            return False
        except BaseException:  # stopped in the middle: nobody knows if it was charged
            self._release(spec, now, charged=True)
            raise
        report.requests_sent += len(result.page_counts) or 1
        report.cost_usd += result.cost_usd
        waiting = self.store_page(spec, page, result, report, at=now)
        self.on_page(report, waiting)
        self._log_search(spec, page, "ok", started)
        return result.has_more

    def _release(self, spec: QuerySpec, now: datetime, *, charged: bool) -> None:
        with session_scope(self.factory) as s:
            Repos(s).search_queries.release(spec.query, self.provider.name, now, charged=charged)

    def store_page(
        self,
        spec: QuerySpec,
        page: int,
        result: SearchPage,
        report: DiscoveryReport,
        *,
        at: datetime | None = None,
    ) -> list[str]:
        """Record a paid search and the sites it found, together or not at all.
        Several pages from one request are recorded one by one: each was billed."""
        at = at or self.clock()
        counts = result.page_counts or (len(result.results),)
        last = len(counts) - 1
        with session_scope(self.factory) as s:
            for i, results_count in enumerate(counts):
                Repos(s).search_queries.record(
                    spec.query,
                    self.provider.name,
                    page + i,
                    results_count,
                    run_at=at,
                    has_more=i < last or result.has_more,
                )
            Repos(s).search_queries.release(spec.query, self.provider.name, at)  # pages not billed
            return self._store_results(s, spec, result, report)

    def store_results(self, spec: QuerySpec, result: SearchPage, report: DiscoveryReport) -> None:
        """Sites from a saved response: nothing was paid, so no search is recorded."""
        with session_scope(self.factory) as s:
            self._store_results(s, spec, result, report)

    def _store_results(
        self, s: Session, spec: QuerySpec, result: SearchPage, report: DiscoveryReport
    ) -> list[str]:
        source = f"search:{self.provider.name}"
        report.results_seen += len(result.results)
        found = [Candidate(r.url, spec.niche, source) for r in result.results]
        return self._store(s, found, report)

    def _log_search(
        self, spec: QuerySpec, page: int, status: str, started: float, error: str | None = None
    ) -> None:
        duration_ms = int((time.monotonic() - started) * 1000)
        with session_scope(self.factory) as s:
            Repos(s).crawl_log.add(
                stage="search",
                status=status,
                run_id=self.run_id,
                error=error,
                duration_ms=duration_ms,
            )
        log.info(
            "discovery.search",
            query=spec.query,
            page=page,
            status=status,
            duration_ms=duration_ms,
            error=error,
        )

    # ----------------------------------------------------------------- store

    def _store(self, s: Session, candidates: list[Candidate], report: DiscoveryReport) -> list[str]:
        """Returns the domains that now wait to be crawled."""
        unique: dict[str, Candidate] = {}
        for c in candidates:
            domain = try_normalise_domain(c.value)
            if domain is None:
                report.invalid += 1
            elif domain in unique or domain in self._seen:
                report.duplicates += 1
                if domain in unique and better_page(c.page, unique[domain].page):
                    unique[domain] = replace(unique[domain], value=c.value)
            elif self.blocklist.is_blocked(domain):
                report.blocked += 1
            else:
                unique[domain] = c
        if not unique:
            return []

        waiting: list[str] = []
        self._seen.update(unique)
        repos = Repos(s)
        recent = repos.websites.recently_crawled(
            unique, self.config.crawl.recrawl_after_days, now=self.clock()
        )
        for domain, cand in unique.items():
            existing = repos.websites.get(domain)
            if existing is None:
                repos.websites.upsert(
                    domain, niche=cand.niche, status=SiteStatus.NEW, found_url=cand.page
                )
                report.new_sites += 1
                waiting.append(domain)
                continue
            if better_page(cand.page, existing.found_url):
                repos.websites.upsert(domain, found_url=cand.page)
            if not existing.niche and cand.niche:
                repos.websites.upsert(domain, niche=cand.niche)
            if existing.status in RULED_OUT or existing.excluded:
                report.ruled_out += 1
            elif domain in recent:
                report.recently_crawled += 1
            elif existing.status == SiteStatus.NEW:
                report.already_queued += 1
                waiting.append(domain)
            else:
                repos.websites.set_status(existing.id, SiteStatus.NEW, skip_reason=None)
                report.requeued_sites += 1
                waiting.append(domain)
        return waiting


def better_page(new: str | None, old: str | None) -> bool:
    """Keep the first page found, unless a later one looks more like an invitation."""
    if new is None:
        return False
    return old is None or (names_guidelines(new) and not names_guidelines(old))


def _public(report: DiscoveryReport) -> dict:
    data = dict(report.__dict__)
    data.pop("errors", None)
    return data
