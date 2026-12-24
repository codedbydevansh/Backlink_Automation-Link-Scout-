"""Run orchestration: start a run, resume one after a crash, re-queue the DLQ."""

from __future__ import annotations

import time
from collections.abc import Collection
from dataclasses import dataclass, field

import structlog
from redis import Redis
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig
from prospector.queue.checkpoint import RunRepo
from prospector.queue.connection import DEFAULT_PRIORITY
from prospector.queue.control import ActiveRunError, create_run, enqueue_discovery
from prospector.queue.dlq import DeadLetterRepo
from prospector.queue.enqueue import clear_queues, enqueue_domain, find_orphans
from prospector.queue.locks import lock_ms_left
from prospector.queue.run_state import discovery_lock_name
from prospector.storage.db import session_scope
from prospector.storage.models import RunPhase, RunStatus, SiteStatus
from prospector.storage.repositories import WebsiteRepo

log = structlog.get_logger(__name__)

RETRY_PRIORITY = 2  # DLQ re-tries go to the low-priority queue


class UnfinishedRunError(RuntimeError):
    def __init__(self, run_id: str) -> None:
        super().__init__(
            f"Run {run_id} is not finished. Continue it with `prospector run --resume`, "
            "or start fresh with `prospector run --abandon-previous`."
        )
        self.run_id = run_id


class NothingToResumeError(RuntimeError):
    pass


@dataclass
class RunPlan:
    run_id: str
    items: int = 0
    enqueued: int = 0
    already_queued: int = 0
    resumed: bool = False
    searching: bool = False  # the search of this run is not finished: it goes on
    domains: list[str] = field(default_factory=list)


def _enqueue_all(
    conn: Redis,
    config: AppConfig,
    plan: RunPlan,
    domains: list[str],
    *,
    priority: int,
    abandoned: Collection[str] = (),
) -> None:
    for domain in domains:
        if enqueue_domain(
            conn,
            domain,
            plan.run_id,
            config,
            priority=priority,
            replace_abandoned=domain in abandoned,
        ):
            plan.enqueued += 1
        else:
            plan.already_queued += 1
    plan.domains = domains


def start_run(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    *,
    limit: int | None = None,
    abandon_previous: bool = False,
    priority: int = DEFAULT_PRIORITY,
    only: Collection[str] | None = None,
    max_pages: int | None = None,
    save_pages: bool = False,
) -> RunPlan:
    """New run over every website with status ``new`` (or just the ``only`` domains).

    ``max_pages`` caps the pages per site for this run, below ``crawl.max_pages_per_site``.
    """
    with session_scope(factory) as s:
        runs = RunRepo(s)
        previous = runs.latest_unfinished()
        if previous is not None:
            if not abandon_previous:
                raise UnfinishedRunError(previous.run_id)
            runs.set_status(previous, RunStatus.STOPPED, message="Abandoned for a new run.")
            dropped = clear_queues(conn)
            log.warning("run.abandoned", run_id=previous.run_id, dropped_jobs=dropped)

        sites = WebsiteRepo(s).list_by_status(SiteStatus.NEW)
        if only is not None:
            sites = [w for w in sites if w.domain in only]
        sites = sites[:limit] if limit else sites
        run = create_run(s, status=RunStatus.RUNNING, max_pages=max_pages, save_pages=save_pages)
        runs.add_items(run.run_id, [w.id for w in sites])
        plan = RunPlan(run_id=run.run_id, items=len(sites))
        domains = [w.domain for w in sites]

    _enqueue_all(conn, config, plan, domains, priority=priority)
    log.info("run.started", run_id=plan.run_id, items=plan.items, enqueued=plan.enqueued)
    if plan.items == 0:
        with session_scope(factory) as s:
            RunRepo(s).finish_if_done(plan.run_id)
    return plan


def _search_is_running(conn: Redis, run_id: str, lock_ttl: float) -> bool:
    """A live worker keeps renewing the lock of its search; that of a killed one runs out."""
    name = discovery_lock_name(run_id)
    left, waited = lock_ms_left(conn, name), 0.0
    while left and waited <= lock_ttl + 1:
        time.sleep(0.5)
        waited += 0.5
        before, left = left, lock_ms_left(conn, name)
        if left > before:
            return True
    return left > 0


def resume_run(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    *,
    run_id: str | None = None,
) -> RunPlan:
    """Re-enqueue every unfinished item of ``run_id`` (default: latest unfinished run), and
    its search if that is not finished. Searches that were paid for are not repeated.

    Jobs still waiting in Redis, or running in a live worker, are left alone. Jobs whose
    worker was killed are replaced; telling them apart can take ``queue.lock_ttl`` seconds.
    """
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.get(run_id) if run_id else runs.latest_unfinished()
        if run is None:
            raise NothingToResumeError(
                f"No run {run_id} found." if run_id else "There is no unfinished run to resume."
            )
        items = runs.unfinished_items(run.run_id)
        if run.status in (RunStatus.PAUSED.value, RunStatus.FAILED.value):
            runs.set_status(run, RunStatus.RUNNING, message="")
        searching = run.phase == RunPhase.DISCOVERY.value
        plan = RunPlan(run.run_id, items=len(items), resumed=True, searching=searching)

    domains = [domain for _, domain in items]
    orphans = find_orphans(conn, domains, config.queue.lock_ttl)
    _enqueue_all(conn, config, plan, domains, priority=DEFAULT_PRIORITY, abandoned=orphans)
    if searching and not _search_is_running(conn, plan.run_id, config.queue.lock_ttl):
        enqueue_discovery(conn, plan.run_id)  # one too many does no harm: it finds nothing to do
    log.info(
        "run.resumed", run_id=plan.run_id, items=plan.items, enqueued=plan.enqueued,
        searching=searching,
    )  # fmt: skip
    if not items:
        with session_scope(factory) as s:
            RunRepo(s).finish_if_done(plan.run_id)
    return plan


def retry_failed(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    *,
    limit: int | None = None,
) -> RunPlan:
    """Move dead-lettered domains into a new run on the low-priority queue."""
    with session_scope(factory) as s:
        dlq = DeadLetterRepo(s)
        dead = dlq.list(limit=limit)
        runs = RunRepo(s)
        try:
            run = create_run(s, status=RunStatus.RUNNING, source="retry")
        except ActiveRunError as exc:
            raise UnfinishedRunError(exc.run_id) from None
        ids = [dl.website_id for dl, _ in dead]
        runs.add_items(run.run_id, ids)
        websites = WebsiteRepo(s)
        for wid in ids:
            websites.set_status(wid, SiteStatus.NEW, skip_reason=None)
        dlq.remove(ids)
        plan = RunPlan(run_id=run.run_id, items=len(ids))
        domains = [domain for _, domain in dead]

    _enqueue_all(conn, config, plan, domains, priority=RETRY_PRIORITY)
    if not domains:
        with session_scope(factory) as s:
            RunRepo(s).finish_if_done(plan.run_id)
    log.info("run.retry_failed", run_id=plan.run_id, items=plan.items)
    return plan


def run_summary(factory: sessionmaker[Session], run_id: str) -> dict:
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.get(run_id)
        return {
            "run_id": run_id,
            "status": run.status if run else "unknown",
            "total": run.total if run else 0,
            "states": runs.counts(run_id),
            "dead_letters": DeadLetterRepo(s).count(),
        }
