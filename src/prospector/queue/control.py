"""Run control: start, pause, resume, stop, retry. The CLI and the dashboard both use this.

The state of a run lives in ``crawl_runs.status``. Workers ask for it before every site and
every page, so nothing here talks to a worker directly:

    queued -> running -> completed
                 |-> pausing  -> paused  -> running (resume)
                 |-> stopping -> stopped
                 |-> failed (no worker left)  -> running (resume)

A run is "paused" or "stopped" only once no worker is busy with it any more; until then it is
"pausing" or "stopping". Asking twice for the same thing changes nothing.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import datetime, timedelta

import structlog
from redis import Redis
from rq.exceptions import DeserializationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig
from prospector.queue.checkpoint import RunRepo, new_run_id
from prospector.queue.connection import (
    DEFAULT_PRIORITY,
    HIGH,
    get_queue,
    get_queues,
    goodbye_key,
)
from prospector.queue.dlq import DeadLetterRepo
from prospector.queue.enqueue import clear_queues, enqueue_domain, queued_job_count, started_jobs
from prospector.queue.locks import is_locked
from prospector.queue.run_state import (
    ENDED,
    HELD,
    RunStoppedError,
    begin_site,
    discovery_lock_name,
    settle,
    stop_check,
)
from prospector.queue.workers import InProcessWorker
from prospector.storage import audit
from prospector.storage.db import session_scope
from prospector.storage.models import (
    ACTIVE_RUN_STATES,
    UNFINISHED_STATES,
    CrawlRun,
    DeadLetter,
    ItemState,
    RunItem,
    RunPhase,
    RunStatus,
    SiteStatus,
    Website,
    WorkerHeartbeat,
    utcnow,
)

__all__ = ["RunStoppedError", "begin_site", "settle", "stop_check"]

log = structlog.get_logger(__name__)

WORKER_OFFLINE_AFTER = 60  # seconds without a sign of life
FORGET_WORKER_AFTER = timedelta(hours=1)
ORPHAN_GRACE = 15  # a site this fresh may not have taken its lock yet
RETRY_PRIORITY = 2
DISCOVERY_TIMEOUT = 4 * 3600  # one query can take minutes; there may be many


class RunConflictError(RuntimeError):
    """The run is in a state that does not allow this (HTTP 409)."""


class ActiveRunError(RunConflictError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"Run {run_id} is still active. Only one run at a time.")
        self.run_id = run_id


class RunNotFoundError(LookupError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"No run {run_id}")


# ------------------------------------------------------------------------- start a run


def niche_filter(config: AppConfig, niches: Collection[str]) -> list[str] | None:
    """None = no filter. A run over all niches also takes the sites that have none, such as
    seeds without a niche."""
    return None if set(config.niches) <= set(niches) else list(niches)


def waiting_sites(
    s: Session, niches: Collection[str] | None = None, limit: int | None = None
) -> list[Website]:
    """Sites that were found but not crawled yet, oldest first."""
    stmt = select(Website).where(
        Website.status == SiteStatus.NEW.value, Website.excluded.is_(False)
    )
    if niches:
        stmt = stmt.where(Website.niche.in_(list(niches)))
    stmt = stmt.order_by(Website.id)
    return list(s.execute(stmt.limit(limit) if limit else stmt).scalars())


def create_run(
    s: Session,
    *,
    status: RunStatus,
    phase: RunPhase = RunPhase.CRAWL,
    source: str = "cli",
    actor: str = "cli",
    **fields: object,
) -> CrawlRun:
    """Insert the one active run. The database refuses a second one, whoever asks."""
    runs = RunRepo(s)
    if (active := runs.active()) is not None:
        raise ActiveRunError(active.run_id)
    run = CrawlRun(
        run_id=new_run_id(),
        status=status.value,
        phase=phase.value,
        source=source,
        requested_by=actor[:100],
        **fields,
    )
    s.add(run)
    try:
        s.flush()
    except IntegrityError:  # somebody else was a moment faster
        s.rollback()
        active = RunRepo(s).active()
        raise ActiveRunError(active.run_id if active else "?") from None
    audit.record(
        s, actor, "run.start", "run", run.run_id,
        new={k: v for k, v in fields.items() if v is not None} | {"source": source},
    )  # fmt: skip
    return run


def request_run(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    *,
    niches: list[str] | None = None,
    pages: int = 0,
    site_limit: int | None = None,
    searches_planned: int = 0,
    source: str = "dashboard",
    actor: str = "cli",
) -> str:
    """Start a run: search (``pages`` per query; 0 = no search) and crawl. Returns at once;
    the workers do everything."""
    niches = list(niches or config.niches)
    with session_scope(factory) as s:
        run = create_run(
            s,
            status=RunStatus.QUEUED,
            phase=RunPhase.DISCOVERY if pages else RunPhase.CRAWL,
            source=source,
            actor=actor,
            niches=niches,
            pages=pages,
            site_limit=site_limit,
            searches_planned=searches_planned if pages else 0,
        )
        run_id = run.run_id
        sites = waiting_sites(s, niche_filter(config, niches), site_limit)
        RunRepo(s).add_items(run_id, [w.id for w in sites])
        domains = [w.domain for w in sites]
    _enqueue_some(conn, config, run_id, domains)
    if pages:
        enqueue_discovery(conn, run_id)
    else:
        settle(factory, conn, run_id)
    log.info("run.requested", run_id=run_id, sites=len(domains), pages=pages)
    return run_id


def _enqueue(
    conn: Redis,
    config: AppConfig,
    run_id: str,
    domains: Iterable[str],
    *,
    priority: int = DEFAULT_PRIORITY,
    orphans: Collection[str] = (),
) -> None:
    for domain in domains:
        enqueue_domain(
            conn, domain, run_id, config, priority=priority, replace_abandoned=domain in orphans
        )


AT_ONCE = 300  # sites queued while the caller waits; that takes about a second


def _enqueue_some(conn: Redis, config: AppConfig, run_id: str, domains: list[str]) -> None:
    """Queue the first sites now and leave the rest of a long list to a worker, so that nobody
    waits a minute for the page to answer."""
    _enqueue(conn, config, run_id, domains[:AT_ONCE])
    if len(domains) > AT_ONCE:
        from prospector.queue.discovery_job import feed_run

        get_queue(conn, HIGH).enqueue_call(
            feed_run, args=(run_id,), timeout=DISCOVERY_TIMEOUT, result_ttl=3600
        )


def feed(factory: sessionmaker[Session], conn: Redis, config: AppConfig, run_id: str) -> int:
    """Queue every waiting site of the run that has no job yet. Stops when the run does."""
    with session_scope(factory) as s:
        domains = [domain for _, domain in RunRepo(s).unfinished_items(run_id)]
    added = 0
    for start in range(0, len(domains), 100):
        with session_scope(factory) as s:
            run = RunRepo(s).get(run_id)
            if run is None or run.status in HELD or run.status in ENDED:
                break  # paused or stopped meanwhile; going on queues them again
        for domain in domains[start : start + 100]:
            added += enqueue_domain(conn, domain, run_id, config)
    return added


def enqueue_discovery(conn: Redis, run_id: str) -> None:
    from prospector.queue.discovery_job import run_discovery

    get_queue(conn, HIGH).enqueue_call(
        run_discovery, args=(run_id,), timeout=DISCOVERY_TIMEOUT, result_ttl=3600
    )


def add_sites(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    run_id: str,
    domains: list[str],
    *,
    priority: int = DEFAULT_PRIORITY,
) -> int:
    """Put more sites into a run, up to its site limit. Returns how many were added."""
    with session_scope(factory) as s:
        run = RunRepo(s).lock(run_id)
        if run is None or run.status in ENDED:
            return 0
        stmt = select(Website).where(Website.domain.in_(domains), Website.excluded.is_(False))
        sites = {w.domain: w for w in s.execute(stmt).scalars()}
        known = set(s.execute(select(RunItem.website_id).where(RunItem.run_id == run_id)).scalars())
        fresh = [sites[d] for d in domains if d in sites and sites[d].id not in known]
        if run.site_limit is not None:
            fresh = fresh[: max(0, run.site_limit - len(known))]
        RunRepo(s).add_items(run_id, [w.id for w in fresh])
        held = run.status in HELD
        names = [w.domain for w in fresh]
    if not held:
        if priority == DEFAULT_PRIORITY:
            _enqueue_some(conn, config, run_id, names)
        else:
            _enqueue(conn, config, run_id, names, priority=priority)
    return len(names)


def crawl_sites(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    website_ids: Collection[int],
    *,
    actor: str,
    source: str = "recrawl",
    priority: int = DEFAULT_PRIORITY,
) -> tuple[str, int]:
    """Crawl these sites (again). Costs no searches. They join the active run if there is
    one, otherwise they get a run of their own. Returns (run id, sites added)."""
    with session_scope(factory) as s:
        stmt = select(Website).where(Website.id.in_(website_ids), Website.excluded.is_(False))
        sites = list(s.execute(stmt.order_by(Website.id)).scalars())
        if not sites:
            raise RunConflictError("None of these sites can be crawled: they are excluded.")
        active = RunRepo(s).active()
        run_id = active.run_id if active is not None else None
        if active is not None:
            audit.record(s, actor, f"run.{source}", "run", run_id, new={"sites": len(sites)})
            # a site this run already dealt with gets another turn
            s.execute(
                delete(RunItem).where(
                    RunItem.run_id == run_id,
                    RunItem.website_id.in_([w.id for w in sites]),
                    RunItem.state.not_in(UNFINISHED_STATES),
                )
            )
        else:
            run_id = create_run(s, status=RunStatus.QUEUED, source=source, actor=actor).run_id
        for w in sites:
            w.status, w.skip_reason = SiteStatus.NEW.value, None
        DeadLetterRepo(s).remove([w.id for w in sites])
        domains = [w.domain for w in sites]
    return run_id, add_sites(factory, conn, config, run_id, domains, priority=priority)


def retry_failures(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    *,
    run_id: str | None = None,
    actor: str,
) -> tuple[str, int]:
    """Try the temporary failures again (of one run, or all). Permanent ones, such as a page
    that is gone, and sites that a rule excluded are never in the dead-letter table."""
    with session_scope(factory) as s:
        stmt = select(DeadLetter.website_id)
        if run_id is not None:
            stmt = stmt.where(DeadLetter.run_id == run_id)
        ids = list(s.execute(stmt).scalars())
    if not ids:
        raise RunConflictError("There are no temporary failures to retry.")
    return crawl_sites(
        factory, conn, config, ids, actor=actor, source="retry", priority=RETRY_PRIORITY
    )


# --------------------------------------------------------------- pause / resume / stop


def _change(
    factory: sessionmaker[Session],
    run_id: str,
    *,
    action: str,
    allowed: Collection[RunStatus],
    already: Collection[RunStatus],
    to: RunStatus,
    actor: str,
) -> str:
    """One checked state change; returns the state before it."""
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.lock(run_id)
        if run is None:
            raise RunNotFoundError(run_id)
        before = run.status
        if before in {a.value for a in already}:
            return before
        if before not in {a.value for a in allowed}:
            raise RunConflictError(f"A run that is {before} cannot be {action}.")
        if before == RunStatus.FAILED.value and (other := runs.active()) is not None:
            raise ActiveRunError(other.run_id)
        runs.set_status(run, to, message="" if to == RunStatus.RUNNING else None)
        audit.record(
            s, actor, f"run.{action}", "run", run_id, old={"status": before},
            new={"status": to.value},
        )  # fmt: skip
        return before


def pause(factory: sessionmaker[Session], conn: Redis, run_id: str, *, actor: str = "cli") -> None:
    _change(
        factory, run_id, action="paused", actor=actor, to=RunStatus.PAUSING,
        allowed=(RunStatus.QUEUED, RunStatus.RUNNING),
        already=(RunStatus.PAUSING, RunStatus.PAUSED),
    )  # fmt: skip
    clear_queues(conn)  # nobody takes a new site; resume queues them again
    settle(factory, conn, run_id)


def stop(factory: sessionmaker[Session], conn: Redis, run_id: str, *, actor: str = "cli") -> None:
    _change(
        factory, run_id, action="stopped", actor=actor, to=RunStatus.STOPPING,
        allowed=(
            RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.PAUSING, RunStatus.PAUSED,
        ),
        already=(RunStatus.STOPPING, RunStatus.STOPPED),
    )  # fmt: skip
    clear_queues(conn)
    settle(factory, conn, run_id)


def resume(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    run_id: str,
    *,
    actor: str = "cli",
) -> None:
    """Continue where the run left off. Searches that were paid for are not repeated."""
    before = _change(
        factory, run_id, action="resumed", actor=actor, to=RunStatus.RUNNING,
        allowed=(RunStatus.PAUSED, RunStatus.FAILED),
        already=(RunStatus.QUEUED, RunStatus.RUNNING),
    )  # fmt: skip
    if before in (RunStatus.PAUSED.value, RunStatus.FAILED.value):
        requeue(factory, conn, config, run_id)


def requeue(factory: sessionmaker[Session], conn: Redis, config: AppConfig, run_id: str) -> int:
    """Queue every site of the run that nobody is working on. Returns how many are left."""
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.get(run_id)
        items = runs.unfinished_items(run_id)
        searching = run is not None and run.phase == RunPhase.DISCOVERY.value
    domains = [domain for _, domain in items]
    started = started_jobs(conn, domains)
    free = {d for d in started if not is_locked(conn, d)}
    # first those whose worker may be gone: only this call can tell
    _enqueue(conn, config, run_id, [d for d in domains if d in started], orphans=free)
    _enqueue_some(conn, config, run_id, [d for d in domains if d not in started])
    if searching and not is_locked(conn, discovery_lock_name(run_id)):
        enqueue_discovery(conn, run_id)
    settle(factory, conn, run_id)
    return len(domains)


# ------------------------------------------------------------------- health and repair


def sync_workers(factory: sessionmaker[Session], conn: Redis) -> list[dict]:
    """Copy the workers' signs of life from Redis to the database and judge them there.

    Redis forgets a killed worker after a minute. The table remembers it, so it can be shown
    as offline instead of silently missing."""
    now = utcnow()
    seen: dict[str, WorkerHeartbeat] = {}
    for w in InProcessWorker.all(connection=conn):
        beat = w.last_heartbeat
        if w.death_date is not None:
            continue
        beat = beat.replace(tzinfo=now.tzinfo) if beat and beat.tzinfo is None else beat
        try:
            job = w.get_current_job()
            domain = job.args[0] if job is not None and len(job.args) == 2 else None
        except DeserializationError:  # not a job of ours
            domain = None
        seen[w.name] = WorkerHeartbeat(
            name=w.name, hostname=w.hostname, seen_at=beat or now, current_domain=domain
        )
    with session_scope(factory) as s:
        for row in seen.values():
            s.merge(row)
        s.flush()
        rows = list(s.execute(select(WorkerHeartbeat)).scalars())
        newest_on_host = {}
        for row in sorted(rows, key=lambda r: r.seen_at):
            newest_on_host[row.hostname] = row.name
        out = []
        for row in rows:
            online = row.name in seen and (now - row.seen_at).total_seconds() < WORKER_OFFLINE_AFTER
            replaced = newest_on_host[row.hostname] != row.name and not online
            left = not online and conn.exists(goodbye_key(row.name))
            if left or replaced or now - row.seen_at > FORGET_WORKER_AFTER:
                s.delete(row)  # shut down properly, restarted, or long gone
                continue
            out.append(
                {
                    "name": row.name,
                    "hostname": row.hostname,
                    "online": online,
                    "seen_at": row.seen_at,
                    "domain": row.current_domain if online else None,
                }
            )
    return sorted(out, key=lambda w: (not w["online"], w["name"]))


def reconcile(
    factory: sessionmaker[Session],
    conn: Redis,
    config: AppConfig,
    *,
    now: datetime | None = None,
) -> RunStatus | None:
    """Repair the active run after a crash. Safe to call at any time, by anybody."""
    now = now or utcnow()
    workers = sync_workers(factory, conn)
    online = [w for w in workers if w["online"]]
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.active()
        if run is None or run.status == RunStatus.PAUSED.value:
            return None
        run_id, status, since = run.run_id, run.status, run.state_changed_at
        old = now - timedelta(seconds=ORPHAN_GRACE)
        stmt = (
            select(RunItem.website_id, Website.domain)
            .join(Website, Website.id == RunItem.website_id)
            .where(
                RunItem.run_id == run_id,
                RunItem.state == ItemState.RUNNING.value,
                RunItem.updated_at < old,
            )
        )
        orphans = [(wid, d) for wid, d in s.execute(stmt) if not is_locked(conn, d)]
        for wid, _ in orphans:
            runs.set_item_state(run_id, wid, ItemState.PENDING)
        idle = not runs.running_count(run_id)
    if orphans:
        log.warning("run.orphans", run_id=run_id, sites=[d for _, d in orphans])

    if not online and idle and not is_locked(conn, discovery_lock_name(run_id)):
        last = max((w["seen_at"] for w in workers), default=since)
        waited = (now - max(last, since)).total_seconds()
        if status in (RunStatus.RUNNING.value, RunStatus.QUEUED.value):
            if waited < WORKER_OFFLINE_AFTER:
                return None
            with session_scope(factory) as s:
                runs = RunRepo(s)
                run = runs.lock(run_id)
                if run is None or run.status != status:
                    return None
                runs.set_status(
                    run, RunStatus.FAILED,
                    message="No worker was online. Start the workers, then resume the run.",
                )  # fmt: skip
            log.error("run.no_workers", run_id=run_id)
            return RunStatus.FAILED
    waiting = status == RunStatus.QUEUED.value and since < old  # not just asked for
    if online and (waiting or status == RunStatus.RUNNING.value):
        lost = idle and queued_job_count(conn) == 0
        if orphans or lost:
            requeue(factory, conn, config, run_id)
    return settle(factory, conn, run_id)


def is_active(status: str) -> bool:
    return status in ACTIVE_RUN_STATES


def queue_lengths(conn: Redis) -> int:
    return sum(q.count for q in get_queues(conn))
