"""RQ job: the search part of a run. Sites are queued for crawling as they are found."""

from __future__ import annotations

import asyncio

import structlog

from prospector.config import AppContext, ConfigError, load_settings
from prospector.discovery.providers import SearchProvider, make_provider
from prospector.discovery.providers.base import FatalProviderError, QuotaExceededError
from prospector.discovery.service import DiscoveryReport, DiscoveryService
from prospector.observability.logging import log_context
from prospector.queue.checkpoint import RunRepo
from prospector.queue.control import add_sites, feed
from prospector.queue.jobs import WorkerContext, get_worker_context
from prospector.queue.locks import DomainLock
from prospector.queue.run_state import discovery_lock_name, settle
from prospector.storage.db import session_scope
from prospector.storage.models import RunItem, RunPhase, RunStatus

log = structlog.get_logger(__name__)


def _provider(wc: WorkerContext, pages: int) -> SearchProvider:
    ctx = AppContext(settings=load_settings(), config=wc.config)
    return make_provider(ctx, pages=pages)


def run_discovery(run_id: str) -> str:
    with log_context(run_id=run_id):
        wc = get_worker_context()
        lock = DomainLock(wc.redis, discovery_lock_name(run_id), wc.config.queue.lock_ttl)
        if not lock.acquire():
            return "already running"  # a second job for the same run: nothing to do
        lock.keep_alive()
        try:
            outcome = _search(wc, run_id)
        finally:
            lock.release()
        settle(wc.session_factory, wc.redis, run_id)
        return outcome


def feed_run(run_id: str) -> str:
    """RQ job: queue the many sites of a large run (see ``control.feed``)."""
    with log_context(run_id=run_id):
        wc = get_worker_context()
        added = feed(wc.session_factory, wc.redis, wc.config, run_id)
        settle(wc.session_factory, wc.redis, run_id)
        return f"{added} sites queued"


def _search(wc: WorkerContext, run_id: str) -> str:
    factory = wc.session_factory
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.lock(run_id)
        if run is None or run.phase != RunPhase.DISCOVERY.value:
            return "nothing to search"
        if run.status == RunStatus.QUEUED.value:
            runs.set_status(run, RunStatus.RUNNING)
        elif run.status != RunStatus.RUNNING.value:
            return run.status
        niches, pages, limit = list(run.niches or []), run.pages, run.site_limit
        used_before, cost_before = run.searches_used, run.cost_usd

    search = wc.config.search.model_copy(update={"max_pages": pages})
    config = wc.config.model_copy(update={"niches": niches, "search": search})

    def full() -> bool:
        if limit is None:
            return False
        with session_scope(factory) as s:
            return s.query(RunItem).filter(RunItem.run_id == run_id).count() >= limit

    def should_stop() -> bool:
        with session_scope(factory) as s:
            run = RunRepo(s).get(run_id)
            if run is None or run.status != RunStatus.RUNNING.value:
                return True
        return full()  # enough sites: more searches would be wasted money

    def on_page(report: DiscoveryReport, domains: list[str]) -> None:
        with session_scope(factory) as s:
            run = RunRepo(s).lock(run_id)
            run.searches_used = used_before + report.requests_sent
            run.cost_usd = cost_before + report.cost_usd
        add_sites(factory, wc.redis, wc.config, run_id, domains)

    async def go() -> DiscoveryReport:
        async with _provider(wc, pages) as provider:
            service = DiscoveryService(
                config, factory, provider, run_id=run_id, should_stop=should_stop, on_page=on_page
            )
            return await service.run()

    message = ""
    try:
        report = asyncio.run(go())
        if report.interrupted and not full():
            return "interrupted"  # paused or stopped: the phase stays, resume continues it
        if report.budget_exhausted:
            message = "Some searches did not run: the monthly budget or the account is used up."
        elif report.provider_errors:
            message = f"{report.provider_errors} searches failed: {report.errors[0]}"
    except QuotaExceededError as exc:
        message = f"Some searches did not run. {exc}"
    except (FatalProviderError, ConfigError) as exc:
        message = f"Search stopped. {exc}"
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.lock(run_id)
        run.phase = RunPhase.CRAWL.value
        if message:
            run.message = message
            log.warning("run.search_incomplete", reason=message)
        nothing = not s.query(RunItem).filter(RunItem.run_id == run_id).count()
        if nothing and message and run.status == RunStatus.RUNNING.value:
            runs.set_status(run, RunStatus.FAILED)
    return message or "ok"
