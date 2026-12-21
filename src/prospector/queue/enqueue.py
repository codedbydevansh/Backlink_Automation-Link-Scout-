"""Enqueue one job per domain, with the domain as the job id (no duplicates)."""

from __future__ import annotations

from redis import Redis
from rq import Callback, Queue, Retry, Worker
from rq.exceptions import DuplicateJobError, NoSuchJobError
from rq.job import Job, JobStatus

from prospector.config import AppConfig
from prospector.queue.connection import DEFAULT_PRIORITY, get_queues, queue_name_for_priority
from prospector.queue.jobs import on_job_failure, process_domain

ACTIVE_STATUSES = {JobStatus.QUEUED, JobStatus.STARTED, JobStatus.SCHEDULED, JobStatus.DEFERRED}
RESULT_TTL = 3600  # keep finished job hashes an hour (debugging); the DB is the record
FAILURE_TTL = 7 * 24 * 3600


def job_id_for(domain: str) -> str:
    """RQ ids allow [A-Za-z0-9_-]. Domains never contain '_', so '.' -> '_' is reversible."""
    return domain.replace(".", "_")


def domain_for_job_id(job_id: str) -> str:
    return job_id.replace("_", ".")


def no_live_workers(conn: Redis) -> bool:
    return Worker.count(connection=conn) == 0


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
    replaced. With ``replace_abandoned`` (resume after a crash, no live workers) a job
    stuck in ``started`` is replaced too.
    """
    queue = Queue(queue_name_for_priority(priority), connection=conn)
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
            existing = Job.fetch(job_id, connection=conn)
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
