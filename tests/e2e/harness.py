"""Runs the full pipeline over a gold set twice and collects what the checks need.

Used by the real e2e test (``test_gold_set.py``) and, against the mocked fixture site,
by ``tests/unit/test_e2e_helpers.py`` so the harness itself is tested offline.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import fakeredis
import httpx
from protego import Protego
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig
from prospector.crawler.fetcher import build_user_agent
from prospector.crawler.pipeline import crawl_site
from prospector.crawler.robots import RobotsPolicy, origin_of, robots_url_for
from prospector.outputs.leads import LeadFilter, lead_rows
from prospector.queue.jobs import WorkerContext, set_worker_context
from prospector.queue.runner import start_run
from prospector.queue.workers import drain, make_worker
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.migrate import upgrade
from prospector.storage.models import CrawlLog, LinkPolicy, SiteStatus, Website
from prospector.storage.repositories import Repos
from tests.e2e.gold import (
    GoldRow,
    LogRow,
    Outcome,
    Report,
    delay_violations,
    disallowed_fetches,
    duplicate_report,
    min_gaps,
    robots_order_violations,
    row_counts,
    score,
)

NICHE = "e2e-gold"


@dataclass
class E2ERun:
    gold: list[GoldRow]
    config: AppConfig
    factory: sessionmaker[Session]
    contact_email: str
    run_ids: list[str] = field(default_factory=list)
    counts: list[dict[str, int]] = field(default_factory=list)
    seconds: list[float] = field(default_factory=list)
    report: Report = field(default_factory=Report)

    # ------------------------------------------------------------ checks

    def log_rows(self) -> list[LogRow]:
        with session_scope(self.factory) as s:
            rows = s.execute(select(CrawlLog).where(CrawlLog.run_id.in_(self.run_ids)))
            return [
                LogRow(r.website_id, r.run_id, r.stage, r.url, r.status, r.duration_ms,
                       r.created_at)
                for r in rows.scalars()
            ]  # fmt: skip

    def duplicates(self) -> dict[str, int]:
        with session_scope(self.factory) as s:
            return duplicate_report(s)

    def gold_websites(self) -> int:
        with session_scope(self.factory) as s:
            return len(s.execute(select(Website.id).where(Website.niche == NICHE)).all())

    def export_domains(self) -> list[str]:
        with session_scope(self.factory) as s:
            return [str(r["domain"]) for r in lead_rows(s, LeadFilter(niche=NICHE))]

    def robots_order_violations(self) -> list[LogRow]:
        return robots_order_violations(self.log_rows())

    def delay_violations(self, tolerance: float = 0.25):
        return delay_violations(self.log_rows(), self.config.crawl.min_delay, tolerance)

    def disallowed_fetches(self) -> list[LogRow]:
        ua = build_user_agent(self.contact_email)
        policies: dict[str, RobotsPolicy | None] = {}

        def allowed(url: str) -> bool | None:
            origin = origin_of(url)
            if origin not in policies:
                policies[origin] = fetch_robots(origin, ua)
            policy = policies[origin]
            return None if policy is None else policy.can_fetch(url, ua)

        return disallowed_fetches(self.log_rows(), allowed)

    def markdown(self) -> str:
        gaps = min_gaps(self.log_rows())
        smallest = f"{min(gaps.values()):.2f} s" if gaps else "n/a"
        return "\n".join([
            "# E2E gold-set report",
            "",
            self.report.markdown(),
            "",
            "Pass times: " + ", ".join(f"{s:.0f} s" for s in self.seconds)
            + f" (min delay {self.config.crawl.min_delay} s between requests to one site)",
            f"Smallest gap between two requests to one site: {smallest}",
            *(f"Rows after pass {n}: {c}" for n, c in enumerate(self.counts, start=1)),
        ])  # fmt: skip


def fetch_robots(origin: str, user_agent: str) -> RobotsPolicy | None:
    """Fetch robots.txt again to audit the crawl; None if it can't be read now."""
    try:
        resp = httpx.get(
            robots_url_for(origin + "/"), headers={"User-Agent": user_agent}, timeout=20,
            follow_redirects=True,
        )  # fmt: skip
    except httpx.HTTPError:
        return None
    if 400 <= resp.status_code < 500 and resp.status_code != 429:
        return RobotsPolicy(origin, allow_all=True)  # RFC 9309: no robots.txt = allowed
    if resp.status_code >= 300:
        return None
    return RobotsPolicy(origin, parser=Protego.parse(resp.text))


# ------------------------------------------------------------------- run


def _add_gold_sites(factory, gold: list[GoldRow]) -> list[int]:
    with session_scope(factory) as s:
        return [Repos(s).websites.upsert(g.domain, niche=NICHE, status="new") for g in gold]


def _run_pass(factory, conn, config: AppConfig) -> tuple[str, float]:
    started = time.monotonic()
    plan = start_run(factory, conn, config)

    def burst() -> None:
        make_worker(conn, simple=True).work(
            burst=True, with_scheduler=True, logging_level="WARNING"
        )

    drain(conn, burst)
    return plan.run_id, time.monotonic() - started


def _outcomes(factory) -> dict[str, Outcome]:
    with session_scope(factory) as s:
        stmt = select(Website, LinkPolicy).outerjoin(
            LinkPolicy, LinkPolicy.website_id == Website.id
        )
        return {
            site.domain: Outcome(
                status=site.status,
                label=policy.final_label if policy else None,
                confidence=policy.confidence if policy else None,
                reason=site.skip_reason,
            )
            for site, policy in s.execute(stmt)
        }


def _counts(factory) -> dict[str, int]:
    with session_scope(factory) as s:
        return row_counts(s)


def run_gold_set(
    gold: list[GoldRow],
    config: AppConfig,
    contact_email: str,
    db_url: str,
    *,
    ollama_url: str | None = None,
) -> E2ERun:
    """Pass 1 crawls the gold set; pass 2 re-adds and re-crawls the same sites.

    Real queue path: ``start_run`` (run checkpoint + RQ jobs) drained by an RQ worker
    that runs the production handler (crawl, extract, classify, store).
    """
    upgrade(db_url)
    factory = make_session_factory(make_engine(db_url))
    conn = fakeredis.FakeStrictRedis(server=fakeredis.FakeServer())
    run = E2ERun(gold, config, factory, contact_email)
    set_worker_context(
        WorkerContext(
            config=config,
            session_factory=factory,
            redis=conn,
            handler=crawl_site,
            contact_email=contact_email,
            ollama_url=ollama_url,
        )
    )
    try:
        _add_gold_sites(factory, gold)
        _record_pass(run, conn)
        run.report = score(gold, _outcomes(factory))

        # discovery finds the same sites again, and they are due for a re-crawl
        ids = _add_gold_sites(factory, gold)
        with session_scope(factory) as s:
            for wid in ids:
                Repos(s).websites.set_status(wid, SiteStatus.NEW)
        _record_pass(run, conn)
    finally:
        set_worker_context(None)
    return run


def _record_pass(run: E2ERun, conn) -> None:
    run_id, seconds = _run_pass(run.factory, conn, run.config)
    run.run_ids.append(run_id)
    run.seconds.append(seconds)
    run.counts.append(_counts(run.factory))
