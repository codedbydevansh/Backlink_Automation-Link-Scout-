"""Enqueue one job per domain, with the domain as the job id (no duplicates)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from redis import Redis
from rq import Callback, Retry
from rq.exceptions import DuplicateJobError, NoSuchJobError
from rq.job import Job, JobStatus

from prospector.config import AppConfig
from prospector.queue.connection import (
    DEFAULT_PRIORITY,
    SafeJob,
    get_queue,
    get_queues,
    queue_name_for_priority,
)
from prospector.queue.jobs import on_job_failure, process_domain
from prospector.queue.locks import lock_ms_left

ACTIVE_STATUSES = {JobStatus.QUEUED, JobStatus.STARTED, JobStatus.SCHEDULED, JobStatus.DEFERRED}
RESULT_TTL = 3600  # keep finished job hashes an hour (debugging); the DB is the record
FAILURE_TTL = 7 * 24 * 3600


def job_id_for(domain: str) -> str:
    """RQ ids allow [A-Za-z0-9_-]. Domains never contain '_', so '.' -> '_' is reversible."""
    return domain.replace(".", "_")


def domain_for_job_id(job_id: str) -> str:
    return job_id.replace("_", ".")


JUST_STARTED_SECONDS = 5  # a job this young may not have taken its lock yet


def find_orphans(
    conn: Redis,
    domains: Iterable[str],
    lock_ttl: float,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> set[str]:
    """Domains whose job says "started" although its worker is gone.

    A live worker keeps renewing the domain lock, so its remaining time goes up again; the
    lock of a killed worker only runs out. Waits at most ``lock_ttl`` seconds, and only if
    there are started jobs at all.
    """
    undecided: dict[str, int] = {}
    orphans: set[str] = set()
    for domain in domains:
        try:
            job = SafeJob.fetch(job_id_for(domain), connection=conn)
        except NoSuchJobError:
            continue
        if job.get_status(refresh=False) == JobStatus.STARTED and not _just_started(job):
            undecided[domain] = lock_ms_left(conn, domain)
    waited = 0.0
    while undecided:
        for domain, before in list(undecided.items()):
            left = lock_ms_left(conn, domain)
            if left == 0:
                orphans.add(domain)
                del undecided[domain]
            elif left > before:
                del undecided[domain]  # renewed: the worker is alive
            else:
                undecided[domain] = left
        if not undecided or waited > lock_ttl + 1:
            break
        sleep(0.5)
        waited += 0.5
    return orphans


def started_jobs(conn: Redis, domains: list[str]) -> set[str]:
    """Those whose job says "started". One round trip for all of them."""
    with conn.pipeline(transaction=False) as pipe:
        for domain in domains:
            pipe.hget(SafeJob.key_for(job_id_for(domain)), "status")
        states = pipe.execute()
    started = JobStatus.STARTED.value.encode()
    return {d for d, state in zip(domains, states, strict=True) if state == started}


def _just_started(job: Job) -> bool:
    if job.started_at is None:
        return False
    started = job.started_at
    started = started if started.tzinfo else started.replace(tzinfo=UTC)
    return (datetime.now(UTC) - started).total_seconds() < JUST_STARTED_SECONDS


def enqueue_domain(
    conn: Redis,
    domain: str,
    run_id: str,
    config: AppConfig,
    *,
    priority: int = DEFAULT_PRIORITY,
    replace_abandoned: bool = False,
) -> bool:
    """Enqueue ``domain`` unless a job for it is already queued/running/scheduled.

    Returns True if a job was enqueued. A finished or failed job with the same id is
    replaced. With ``replace_abandoned`` (resume after a crash, see ``find_orphans``) a job
    stuck in ``started`` is replaced too.
    """
    queue = get_queue(conn, queue_name_for_priority(priority))
    job_id = job_id_for(domain)
    max_retries = config.crawl.max_retries

    def _enqueue() -> None:
        queue.enqueue_call(
            process_domain,
            args=(domain, run_id),
            job_id=job_id,
            unique=True,
            timeout=config.queue.job_timeout,
            result_ttl=RESULT_TTL,
            failure_ttl=FAILURE_TTL,
            meta={"priority": priority, "retry_count": 0, "run_id": run_id},
            retry=Retry(max=max_retries, interval=config.queue.retry_intervals)
            if max_retries
            else None,
            on_failure=Callback(on_job_failure),
        )

    for _ in range(3):  # the existing job may vanish between our calls; just try again
        try:
            _enqueue()
            return True
        except DuplicateJobError:
            pass
        try:
            existing = SafeJob.fetch(job_id, connection=conn)
            status = existing.get_status(refresh=True)
        except NoSuchJobError:
            continue
        if status in ACTIVE_STATUSES and not (replace_abandoned and status == JobStatus.STARTED):
            return False
        existing.delete()
    raise RuntimeError(f"could not enqueue {domain}: job id {job_id} keeps changing")


def queued_job_count(conn: Redis) -> int:
    """Jobs waiting in the queues or scheduled for a retry."""
    return sum(q.count + q.scheduled_job_registry.count for q in get_queues(conn))


def clear_queues(conn: Redis) -> int:
    """Drop every waiting and scheduled job (used when abandoning a run)."""
    removed = 0
    for q in get_queues(conn):
        removed += q.count
        q.empty()
        registry = q.scheduled_job_registry
        for job_id in registry.get_job_ids():
            registry.remove(job_id, delete_job=True)
            removed += 1
    return removed
