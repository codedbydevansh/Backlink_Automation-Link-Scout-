"""Discovery: search queries + seed lists -> ``websites`` rows with status ``new``.

Money guards:
- a (query, provider, page) already run this calendar month is never paid for again;
- no request is sent once this month's request count reaches ``search.monthly_budget``;
- each paid request is recorded in its own committed transaction, so a crash never
  "forgets" a request that was billed.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

import structlog
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig
from prospector.discovery.blocklist import Blocklist
from prospector.discovery.providers.base import (
    FatalProviderError,
    SearchProvider,
    SearchProviderError,
)
from prospector.discovery.query_builder import QuerySpec, build_queries
from prospector.discovery.seeds import Seed
from prospector.domain_utils import try_normalise_domain
from prospector.storage.db import session_scope
from prospector.storage.models import SiteStatus, utcnow
from prospector.storage.repositories import Repos

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Candidate:
    value: str
    niche: str | None
    source: str


@dataclass
class DiscoveryReport:
    queries_planned: int = 0
    requests_sent: int = 0
    requests_cached: int = 0
    provider_errors: int = 0
    budget_exhausted: bool = False
    budget_used: int = 0
    budget_limit: int = 0
    results_seen: int = 0
    seeds_seen: int = 0
    invalid: int = 0
    duplicates: int = 0
    blocked: int = 0
    recently_crawled: int = 0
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
            f"search results:      {self.results_seen}   seeds: {self.seeds_seen}",
            f"dropped:             invalid {self.invalid}, blocklisted {self.blocked}, "
            f"duplicates {self.duplicates}, crawled recently {self.recently_crawled}",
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
    ) -> None:
        self.config = config
        self.factory = session_factory
        self.provider = provider
        self.run_id = run_id
        self.clock = clock
        self.blocklist = Blocklist(config.blocklist)

    # ------------------------------------------------------------------- run

    async def run(self, niche: str | None = None, seeds: Iterable[Seed] = ()) -> DiscoveryReport:
        niches = [niche] if niche else list(self.config.niches)
        queries = build_queries(niches, self.config.footprints)
        report = DiscoveryReport(
            queries_planned=len(queries), budget_limit=self.config.search.monthly_budget
        )

        candidates = [Candidate(s.value, s.niche or niche, s.source) for s in seeds]
        report.seeds_seen = len(candidates)
        candidates += await self._search(queries, report)
        self._store(candidates, report)

        with session_scope(self.factory) as s:
            report.budget_used = Repos(s).search_queries.count_this_cycle(
                self.provider.name, now=self.clock()
            )
        log.info("discovery.finished", run_id=self.run_id, **_public(report))
        return report

    # ---------------------------------------------------------------- search

    async def _search(self, queries: list[QuerySpec], report: DiscoveryReport) -> list[Candidate]:
        found: list[Candidate] = []
        provider = self.provider.name
        per_page = self.config.search.results_per_query
        budget = self.config.search.monthly_budget

        for spec in queries:
            for page in range(1, self.config.search.max_pages + 1):
                now = self.clock()
                with session_scope(self.factory) as s:
                    repo = Repos(s).search_queries
                    cached = repo.find_this_cycle(spec.query, provider, page, now=now)
                    used = repo.count_this_cycle(provider, now=now)
                if cached is not None:
                    report.requests_cached += 1
                    if cached.results_count < per_page:
                        break  # that run reached the last page
                    continue
                if used >= budget:
                    report.budget_exhausted = True
                    log.warning("discovery.budget_exhausted", used=used, budget=budget)
                    return found

                started = time.monotonic()
                try:
                    result = await self.provider.search(spec.query, page)
                except FatalProviderError:
                    raise
                except SearchProviderError as exc:
                    report.provider_errors += 1
                    report.errors.append(f"{spec.query} (page {page}): {exc}")
                    self._log_search(spec, page, "error", started, error=str(exc))
                    break
                report.requests_sent += 1
                report.results_seen += len(result.results)
                with session_scope(self.factory) as s:
                    Repos(s).search_queries.record(
                        spec.query, provider, page, len(result.results), run_at=now
                    )
                self._log_search(spec, page, "ok", started)
                found += [
                    Candidate(r.url, spec.niche, f"search:{provider}") for r in result.results
                ]
                if not result.has_more or len(result.results) < per_page:
                    break
        return found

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

    def _store(self, candidates: list[Candidate], report: DiscoveryReport) -> None:
        unique: dict[str, Candidate] = {}
        for c in candidates:
            domain = try_normalise_domain(c.value)
            if domain is None:
                report.invalid += 1
            elif domain in unique:
                report.duplicates += 1
            elif self.blocklist.is_blocked(domain):
                report.blocked += 1
            else:
                unique[domain] = c
        if not unique:
            return

        now = self.clock()
        with session_scope(self.factory) as s:
            repos = Repos(s)
            recent = repos.websites.recently_crawled(
                unique, self.config.crawl.recrawl_after_days, now=now
            )
            for domain, cand in unique.items():
                existing = repos.websites.get(domain)
                if existing is None:
                    repos.websites.upsert(domain, niche=cand.niche, status=SiteStatus.NEW)
                    report.new_sites += 1
                    continue
                if not existing.niche and cand.niche:
                    repos.websites.upsert(domain, niche=cand.niche)
                if domain in recent:
                    report.recently_crawled += 1
                elif existing.status == SiteStatus.NEW:
                    report.already_queued += 1
                else:
                    repos.websites.set_status(existing.id, SiteStatus.NEW, skip_reason=None)
                    report.requeued_sites += 1


def _public(report: DiscoveryReport) -> dict:
    data = dict(report.__dict__)
    data.pop("errors", None)
    return data
