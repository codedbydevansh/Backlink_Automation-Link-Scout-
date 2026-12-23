"""Worker processes.

On Linux/macOS (Docker) each worker is an RQ ``Worker`` that forks a child per job, so a
crash or timeout in one site cannot take the worker down. Windows has no ``fork`` and no
``SIGALRM``, so real workers refuse to start there: run them in Docker
(``docker compose up -d worker``). ``make_worker`` still returns a ``SimpleWorker`` on
Windows, which the unit tests use in-process.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime

import structlog
from redis import Redis
from rq import SimpleWorker, Worker
from rq.timeouts import TimerDeathPenalty

from prospector.queue.connection import (
    GOODBYE_FOR,
    SafeJob,
    get_queues,
    get_redis,
    goodbye_key,
)

log = structlog.get_logger(__name__)

IS_WINDOWS = os.name == "nt"
WORKER_TTL = 45  # RQ waits 15 s less than this for a job before it reports in again


# One worker also starts the retries that are due. If that one is killed, another takes over at
# its next maintenance; RQ's default of 10 minutes would leave retries waiting that long.
MAINTENANCE_EVERY = 60


class _OurWorker:
    """Runs only ``SafeJob``s, and says goodbye: RQ forgets a worker that stops properly just
    like one that is killed. The note lets only the killed one be shown as offline."""

    job_class = SafeJob

    def register_death(self) -> None:
        super().register_death()
        self.connection.set(goodbye_key(self.name), 1, ex=GOODBYE_FOR)


class ForkingWorker(_OurWorker, Worker):
    pass


class InProcessWorker(_OurWorker, SimpleWorker):
    pass


def make_worker(conn: Redis, *, simple: bool | None = None) -> Worker:
    simple = IS_WINDOWS if simple is None else simple
    cls = InProcessWorker if simple else ForkingWorker
    # signs of life at least every 30 s, also while idle: a silent worker shows after 60 s
    worker = cls(
        get_queues(conn), connection=conn, worker_ttl=WORKER_TTL, job_monitoring_interval=15,
        maintenance_interval=MAINTENANCE_EVERY,
    )  # fmt: skip
    if IS_WINDOWS:
        worker.death_penalty_class = TimerDeathPenalty
    return worker


class WorkersNotSupportedError(RuntimeError):
    def __init__(self) -> None:
        super().__init__(
            "Workers do not run on Windows (no fork). Run them in Docker: "
            "docker compose up -d worker"
        )


def worker_main(redis_url: str, burst: bool) -> None:
    """Entry point of one worker process."""
    if IS_WINDOWS:
        raise WorkersNotSupportedError
    from prospector.observability.logging import configure_logging
    from prospector.observability.sentry import init_from_settings

    configure_logging()  # before RQ starts, so its loggers use our JSON handler
    from prospector.config import ConfigError, load_settings

    with contextlib.suppress(ConfigError):  # settings errors surface on the first job
        settings = load_settings()
        configure_logging(settings.log_format, settings.log_level)
        init_from_settings(settings)
    conn = get_redis(redis_url)
    make_worker(conn).work(burst=burst, with_scheduler=True, logging_level="WARNING")


def run_worker_pool(redis_url: str, count: int, *, burst: bool = True) -> None:
    """Start ``count`` worker processes and wait for them to exit."""
    if count <= 0:
        return
    if IS_WINDOWS:
        raise WorkersNotSupportedError
    if count == 1:
        worker_main(redis_url, burst)
        return
    procs = [
        multiprocessing.Process(target=worker_main, args=(redis_url, burst), daemon=False)
        for _ in range(count)
    ]
    for p in procs:
        p.start()
    try:
        for p in procs:
            p.join()
    except KeyboardInterrupt:
        log.warning("workers.interrupted", note="run `prospector run --resume` to continue")
        for p in procs:
            p.terminate()
        for p in procs:
            p.join(timeout=10)
        raise


def next_scheduled_in(conn: Redis) -> float | None:
    """Seconds until the earliest scheduled retry, or None if nothing is scheduled."""
    earliest: datetime | None = None
    for q in get_queues(conn):
        registry = q.scheduled_job_registry
        for job_id in registry.get_job_ids():
            when = registry.get_scheduled_time(job_id)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            if earliest is None or when < earliest:
                earliest = when
    if earliest is None:
        return None
    return max(0.0, (earliest - datetime.now(UTC)).total_seconds())


def drain(
    conn: Redis,
    run_pool: Callable[[], None],
    *,
    sleep: Callable[[float], None] = time.sleep,
    max_sleep: float = 60.0,
) -> int:
    """Run burst workers until the queues are empty *and* no retry is scheduled.

    Burst workers exit when the queues are empty; retries wait in the scheduled
    registry, so we sleep until the next one is due and start another burst.
    Returns the number of bursts.
    """
    bursts = 0
    while True:
        run_pool()
        bursts += 1
        wait = next_scheduled_in(conn)
        if wait is None:
            return bursts
        log.info("workers.waiting_for_retries", seconds=round(wait, 1))
        sleep(min(wait, max_sleep) + 0.5)
