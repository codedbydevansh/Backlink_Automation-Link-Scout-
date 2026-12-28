"""Traffic, backlinks and spam score on request (see ``site_numbers.py`` for the numbers).

They cost money, so a person approves the sites and the sum first. That approval is a row in
the database and the job gets only its number: nothing in Redis can raise a limit. Each
approval is used once.

    waiting (for the end of a run) -> queued -> running -> done | failed
"""

from __future__ import annotations

from collections.abc import Collection

import structlog
from redis import Redis
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from prospector import site_numbers
from prospector.config import ConfigError
from prospector.discovery.providers.base import SearchProviderError
from prospector.discovery.providers.dataforseo import DataForSeoProvider
from prospector.queue.connection import HIGH, SafeJob, get_queue
from prospector.queue.locks import DomainLock, is_locked
from prospector.storage import audit
from prospector.storage.db import session_scope
from prospector.storage.models import CrawlRun, NumbersRequest, RunStatus, utcnow

log = structlog.get_logger(__name__)

LOCK = "site-numbers"  # one at a time: two would pay twice for the same site
WAIT = 1800  # seconds for the one before to finish
TIMEOUT = 2 * 3600  # the age of a domain takes a second
WORKING = ("queued", "running")


def _job_id(request_id: int) -> str:
    return f"numbers-{request_id}"


def ask(
    s: Session,
    site_ids: Collection[int],
    limit_usd: float,
    *,
    actor: str,
    run_id: str | None = None,
    after_run: bool = False,
) -> int:
    """Write the approval down. ``after_run``: it waits for the end of ``run_id``."""
    row = NumbersRequest(
        run_id=run_id, site_ids=sorted(site_ids), limit_usd=limit_usd, requested_by=actor[:100],
        state="waiting" if after_run else "queued",
    )  # fmt: skip
    s.add(row)
    s.flush()
    new = {"sites": len(site_ids), "limit_usd": round(limit_usd, 4), "after_run": after_run}
    audit.record(s, actor, "numbers.ask", "run" if run_id else "sites", run_id or "-", new=new)
    return row.id


def enqueue_numbers(conn: Redis, request_id: int) -> None:
    get_queue(conn, HIGH).enqueue_call(
        fetch_numbers, args=(request_id,), job_id=_job_id(request_id), timeout=TIMEOUT,
        result_ttl=3600,
    )  # fmt: skip


def run_ended(factory: sessionmaker[Session], conn: Redis, run_id: str) -> None:
    """Start what was waiting for this run. Safe to call at any time, and twice."""
    with session_scope(factory) as s:
        run = s.get(CrawlRun, run_id)
        ended = run.status if run is not None else None
        if ended == RunStatus.COMPLETED.value:
            values: dict[str, object] = {"state": "queued"}
        elif ended == RunStatus.STOPPED.value:
            text = "The run was stopped, so no numbers were bought."
            values = {"state": "failed", "message": text, "finished_at": utcnow()}
        else:
            return
        mine = (NumbersRequest.run_id == run_id, NumbersRequest.state == "waiting")
        stmt = update(NumbersRequest).where(*mine).values(**values).returning(NumbersRequest.id)
        ids = list(s.execute(stmt).scalars())
    if ended == RunStatus.COMPLETED.value:
        for request_id in ids:
            enqueue_numbers(conn, request_id)


def close_lost(s: Session, conn: Redis) -> None:
    """A request whose worker died, or whose job was dropped with the queue, is over."""
    for row in s.execute(select(NumbersRequest).where(NumbersRequest.state.in_(WORKING))).scalars():
        young = (utcnow() - row.created_at).total_seconds() < 15  # its job may not be there yet
        if row.state == "queued":
            alive = young or SafeJob.exists(_job_id(row.id), connection=conn)
        else:
            alive = is_locked(conn, LOCK)
        if not alive:
            _finish(row, "failed", "This broke off. What was paid for is saved; you can go on.")


def _finish(row: NumbersRequest, state: str, message: str, cost: float = 0.0) -> None:
    row.state, row.message, row.cost_usd, row.finished_at = state, message, cost, utcnow()


def fetch_numbers(request_id: int) -> str:
    """RQ job."""
    from prospector.queue.discovery_job import _provider
    from prospector.queue.jobs import get_worker_context

    wc = get_worker_context()
    factory = wc.session_factory
    lock = DomainLock(wc.redis, LOCK, wc.config.queue.lock_ttl)
    if not lock.acquire(wait=WAIT):
        with session_scope(factory) as s:
            _finish(s.get(NumbersRequest, request_id), "failed", "Another request took too long.")
        return "busy"
    lock.keep_alive()
    try:
        with session_scope(factory) as s:
            stmt = select(NumbersRequest).where(NumbersRequest.id == request_id).with_for_update()
            row = s.execute(stmt).scalar_one_or_none()
            if row is None or row.state != "queued":
                return "nothing to do"  # an approval is used once
            row.state = "running"
            sites, limit, actor = list(row.site_ids), row.limit_usd, row.requested_by or "dashboard"
        report = site_numbers.Report()
        try:
            provider = _provider(wc, 1)
            if not isinstance(provider, DataForSeoProvider):
                raise ConfigError("These numbers come from DataForSEO, which is not set up.")
            site_numbers.update_numbers(
                factory, provider, max_cost=limit, only=sites, actor=actor, report=report
            )
            state, message = "done", f"Numbers for {report.sites} sites."
            if report.stopped:
                state, message = "failed", f"Stopped early: {report.stopped}."
            elif not report.sites:
                message = "No site needed numbers, so nothing was bought."
        except (ConfigError, SearchProviderError) as exc:
            state, message = "failed", str(exc)
        except Exception as exc:
            log.exception("numbers.failed", request_id=request_id)
            state, message = "failed", f"This broke off ({type(exc).__name__})."
        with session_scope(factory) as s:
            _finish(s.get(NumbersRequest, request_id), state, message, report.cost_usd)
        log.info("numbers.finished", request_id=request_id, state=state, cost=report.cost_usd)
        return message
    finally:
        lock.release()
