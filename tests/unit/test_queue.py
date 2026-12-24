"""Queue, workers, checkpoint and DLQ against fakeredis + SQLite (no real Redis)."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from rq.job import JobStatus
from rq.scheduler import RQScheduler

from prospector.config import AppConfig, CrawlConfig, QueueConfig
from prospector.queue import workers
from prospector.queue.checkpoint import RunRepo
from prospector.queue.connection import (
    DEFAULT,
    HIGH,
    LOW,
    SafeJob,
    get_queues,
    queue_name_for_priority,
)
from prospector.queue.dlq import DeadLetterRepo
from prospector.queue.enqueue import (
    domain_for_job_id,
    enqueue_domain,
    find_orphans,
    job_id_for,
    queued_job_count,
)
from prospector.queue.jobs import PermanentError, WorkerContext, set_worker_context
from prospector.queue.locks import DomainLock, is_locked
from prospector.queue.runner import (
    NothingToResumeError,
    UnfinishedRunError,
    resume_run,
    retry_failed,
    run_summary,
    start_run,
)
from prospector.queue.workers import drain, make_worker, next_scheduled_in
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import RunStatus, utcnow
from prospector.storage.repositories import Repos

DOMAINS = ["alpha.com", "bad.co.in", "gamma-site.org"]


class Handler:
    """Scripted site handler: per-domain list of outcomes (exception or value)."""

    def __init__(self) -> None:
        self.script: dict[str, list] = {}
        self.calls: list[str] = []

    def __call__(self, domain: str, run_id: str, ctx) -> str:
        self.calls.append(domain)
        outcomes = self.script.get(domain)
        outcome = outcomes.pop(0) if outcomes else "crawled"
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def make_config(max_retries: int = 2, intervals: list[int] | None = None) -> AppConfig:
    return AppConfig(
        niches=["seo"],
        footprints=["write for us"],
        crawl=CrawlConfig(max_retries=max_retries),
        queue=QueueConfig(retry_intervals=intervals or [0], lock_ttl=3),
    )


@pytest.fixture
def factory(engine):
    f = make_session_factory(engine)
    with session_scope(f) as s:
        for d in DOMAINS:
            Repos(s).websites.upsert(d, status="new")
    return f


@pytest.fixture
def handler() -> Handler:
    return Handler()


@pytest.fixture
def wc(factory, conn, handler):
    ctx = WorkerContext(config=make_config(), session_factory=factory, redis=conn, handler=handler)
    set_worker_context(ctx)
    yield ctx
    set_worker_context(None)


def work(conn) -> None:
    make_worker(conn, simple=True).work(burst=True, with_scheduler=True, logging_level="ERROR")


def item_states(factory, run_id: str) -> dict[str, str]:
    with session_scope(factory) as s:
        repos = Repos(s)
        out = {}
        for d in DOMAINS:
            item = RunRepo(s).item(run_id, repos.websites.get(d).id)
            if item:
                out[d] = item.state
        return out


# --------------------------------------------------------------------- basics


def test_job_id_mapping() -> None:
    assert job_id_for("my-site.co.in") == "my-site_co_in"
    assert domain_for_job_id("my-site_co_in") == "my-site.co.in"
    assert job_id_for("xn--bcher-kva.de") == "xn--bcher-kva_de"


@pytest.mark.parametrize(("priority", "queue"), [(9, HIGH), (7, HIGH), (5, DEFAULT), (3, LOW)])
def test_priority_queues(priority: int, queue: str) -> None:
    assert queue_name_for_priority(priority) == queue


def test_enqueue_is_deduplicated(conn) -> None:
    cfg = make_config()
    assert enqueue_domain(conn, "alpha.com", "r1", cfg, priority=8) is True
    assert enqueue_domain(conn, "alpha.com", "r1", cfg, priority=8) is False
    assert enqueue_domain(conn, "alpha.com", "r2", cfg, priority=2) is False  # other queue too
    assert queued_job_count(conn) == 1

    job = SafeJob.fetch("alpha_com", connection=conn)
    assert job.origin == HIGH
    assert job.meta == {"priority": 8, "retry_count": 0, "run_id": "r1"}
    assert job.args == ["alpha.com", "r1"]
    assert job.retries_left == 2


def test_finished_job_can_be_enqueued_again(conn, wc) -> None:
    cfg = make_config()
    with session_scope(wc.session_factory) as s:
        run = RunRepo(s).create("r1")
        RunRepo(s).add_items(run.run_id, [Repos(s).websites.get("alpha.com").id])
    assert enqueue_domain(conn, "alpha.com", "r1", cfg)
    work(conn)
    assert SafeJob.fetch("alpha_com", connection=conn).get_status() == JobStatus.FINISHED
    assert enqueue_domain(conn, "alpha.com", "r1", cfg) is True


def test_domain_lock(conn) -> None:
    a = DomainLock(conn, "alpha.com", 60)
    b = DomainLock(conn, "alpha.com", 60)
    assert a.acquire() and is_locked(conn, "alpha.com")
    assert not b.acquire()
    a.release()
    assert not is_locked(conn, "alpha.com")
    with b as got:
        assert got
    # released after expiry (key gone): no error
    c = DomainLock(conn, "gamma-site.org", 60)
    assert c.acquire()
    conn.delete("prospector:lock:gamma-site.org")
    c.release()


# ------------------------------------------------------------------ full runs


def test_run_processes_every_domain(factory, conn, wc, handler) -> None:
    plan = start_run(factory, conn, wc.config)
    assert plan.items == 3 and plan.enqueued == 3
    work(conn)
    assert sorted(handler.calls) == sorted(DOMAINS)
    assert set(item_states(factory, plan.run_id).values()) == {"done"}
    summary = run_summary(factory, plan.run_id)
    assert summary["status"] == RunStatus.COMPLETED and summary["total"] == 3


def test_retries_then_dead_letter(factory, conn, wc, handler) -> None:
    handler.script["bad.co.in"] = [
        RuntimeError("boom 1"),
        RuntimeError("boom 2"),
        RuntimeError("boom 3"),
    ]
    plan = start_run(factory, conn, wc.config)
    work(conn)

    assert handler.calls.count("bad.co.in") == 3  # 1 attempt + max_retries (2)
    states = item_states(factory, plan.run_id)
    assert states == {"alpha.com": "done", "bad.co.in": "dead", "gamma-site.org": "done"}
    with session_scope(factory) as s:
        [(dl, domain)] = DeadLetterRepo(s).list()
        assert domain == "bad.co.in"
        assert dl.retry_count == 3 and "boom 3" in dl.error and dl.run_id == plan.run_id
        site = Repos(s).websites.get("bad.co.in")
        assert site.status == "failed" and "boom 3" in site.skip_reason
        assert site.last_crawled is not None
        item = RunRepo(s).item(plan.run_id, site.id)
        assert item.attempts == 3
    assert SafeJob.fetch("bad_co_in", connection=conn).meta["retry_count"] == 3
    assert run_summary(factory, plan.run_id)["status"] == "completed"


def test_flaky_domain_recovers(factory, conn, wc, handler) -> None:
    handler.script["alpha.com"] = [TimeoutError("slow")]
    plan = start_run(factory, conn, wc.config)
    work(conn)
    assert handler.calls.count("alpha.com") == 2
    assert item_states(factory, plan.run_id)["alpha.com"] == "done"
    with session_scope(factory) as s:
        assert DeadLetterRepo(s).count() == 0


def test_permanent_error_skips_retries(factory, conn, wc, handler) -> None:
    handler.script["gamma-site.org"] = [PermanentError("domain parked")]
    plan = start_run(factory, conn, wc.config)
    work(conn)
    assert handler.calls.count("gamma-site.org") == 1
    assert item_states(factory, plan.run_id)["gamma-site.org"] == "dead"
    with session_scope(factory) as s:
        assert "domain parked" in DeadLetterRepo(s).list()[0][0].error


def test_domain_held_by_a_live_worker_is_retried_later(factory, conn, handler) -> None:
    """The old test expected the job to end as "locked": the site was then never crawled."""
    set_worker_context(WorkerContext(make_config(intervals=[30]), factory, conn, handler))
    try:
        plan = start_run(factory, conn, make_config(intervals=[30]), limit=1)
        held = DomainLock(conn, plan.domains[0], 60)
        assert held.acquire()
        work(conn)
        held.release()
        assert handler.calls == []  # never two workers on one site
        assert item_states(factory, plan.run_id) == {plan.domains[0]: "retrying"}
        assert next_scheduled_in(conn) is not None
    finally:
        set_worker_context(None)


def test_lock_left_by_a_killed_worker_does_not_lose_the_site(factory, conn, wc, handler) -> None:
    plan = start_run(factory, conn, wc.config, limit=1)
    # kill -9 leaves the lock behind; nobody renews it, so it runs out
    conn.set(f"prospector:lock:{plan.domains[0]}", b"dead-worker", ex=1)
    work(conn)
    assert handler.calls == [plan.domains[0]]
    assert run_summary(factory, plan.run_id)["status"] == "completed"


def test_live_lock_is_renewed(conn) -> None:
    lock = DomainLock(conn, "slow-site.com", 1)
    assert lock.acquire()
    lock.keep_alive()
    time.sleep(1.6)  # longer than the ttl
    assert is_locked(conn, "slow-site.com")
    lock.release()
    assert not is_locked(conn, "slow-site.com")


def _started(conn, domain: str) -> None:
    enqueue_domain(conn, domain, "r1", make_config())
    SafeJob.fetch(job_id_for(domain), connection=conn).set_status(JobStatus.STARTED)


def test_orphans_are_told_apart_from_running_jobs(conn) -> None:
    for domain in DOMAINS:
        _started(conn, domain)
    live = DomainLock(conn, "alpha.com", 1.5)
    assert live.acquire()
    live.keep_alive()
    conn.set("prospector:lock:bad.co.in", b"dead-worker", ex=1)  # killed; lock still there
    try:
        assert find_orphans(conn, DOMAINS, 3) == {"bad.co.in", "gamma-site.org"}
    finally:
        live.release()


def test_resume_replaces_only_the_killed_workers_job(factory, conn, wc) -> None:
    plan = start_run(factory, conn, wc.config)
    SafeJob.fetch(job_id_for("alpha.com"), connection=conn).set_status(JobStatus.STARTED)
    resumed = resume_run(factory, conn, wc.config)
    assert resumed.run_id == plan.run_id
    assert (resumed.enqueued, resumed.already_queued) == (1, 2)
    work(conn)
    assert run_summary(factory, plan.run_id)["states"] == {"done": 3}


def test_run_over_chosen_sites_with_a_page_cap(factory, conn, wc) -> None:
    plan = start_run(factory, conn, wc.config, only=["alpha.com"], max_pages=8, save_pages=True)
    assert plan.domains == ["alpha.com"]
    with session_scope(factory) as s:
        run = RunRepo(s).get(plan.run_id)
        assert (run.max_pages, run.save_pages) == (8, True)


def test_workers_refuse_to_start_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(workers, "IS_WINDOWS", True)
    with pytest.raises(workers.WorkersNotSupportedError, match="docker compose up -d worker"):
        workers.worker_main("redis://localhost:1/0", True)
    with pytest.raises(workers.WorkersNotSupportedError):
        workers.run_worker_pool("redis://localhost:1/0", 2)


def test_scheduled_retries_are_drained(factory, conn, handler) -> None:
    ctx = WorkerContext(make_config(intervals=[30]), factory, conn, handler)
    set_worker_context(ctx)
    slept: list[float] = []

    def fast_forward(seconds: float) -> None:
        """Instead of sleeping, make every scheduled retry due now (no wall-clock race)."""
        slept.append(seconds)
        for q in get_queues(conn):
            registry = q.scheduled_job_registry
            for job_id in registry.get_job_ids():
                conn.zadd(registry.key, {job_id: 0})

    try:
        handler.script["alpha.com"] = [ConnectionError("reset")]
        plan = start_run(factory, conn, ctx.config)
        work(conn)
        assert next_scheduled_in(conn) is not None  # retry waits in the scheduled registry
        bursts = drain(conn, lambda: work(conn), sleep=fast_forward)
        assert bursts == 2  # one finds nothing due yet, one after waiting for the retry
        assert len(slept) == 1 and 25 < slept[0] <= 31  # waited for the 30 s retry
        assert item_states(factory, plan.run_id)["alpha.com"] == "done"
        assert next_scheduled_in(conn) is None
    finally:
        set_worker_context(None)


# --------------------------------------------------------- checkpoint / resume


def test_resume_after_redis_loss(factory, conn, wc, handler) -> None:
    plan = start_run(factory, conn, wc.config)
    with session_scope(factory) as s:  # one domain finished before the "crash"
        wid = Repos(s).websites.get("alpha.com").id
        RunRepo(s).set_item_state(plan.run_id, wid, "done")
    conn.flushdb()  # Redis lost everything

    resumed = resume_run(factory, conn, wc.config)
    assert resumed.run_id == plan.run_id and resumed.resumed
    assert sorted(resumed.domains) == ["bad.co.in", "gamma-site.org"]
    assert resumed.enqueued == 2
    work(conn)
    assert sorted(handler.calls) == ["bad.co.in", "gamma-site.org"]
    assert run_summary(factory, plan.run_id)["status"] == "completed"


def test_resume_skips_jobs_still_queued(factory, conn, wc) -> None:
    start_run(factory, conn, wc.config)
    resumed = resume_run(factory, conn, wc.config)
    assert resumed.enqueued == 0 and resumed.already_queued == 3
    assert queued_job_count(conn) == 3


def test_resume_replaces_orphaned_started_job(conn) -> None:
    cfg = make_config()
    enqueue_domain(conn, "alpha.com", "r1", cfg)
    job = SafeJob.fetch("alpha_com", connection=conn)
    job.set_status(JobStatus.STARTED)  # worker died mid-job
    assert enqueue_domain(conn, "alpha.com", "r1", cfg) is False
    assert enqueue_domain(conn, "alpha.com", "r1", cfg, replace_abandoned=True) is True


def test_unfinished_run_blocks_new_run(factory, conn, wc) -> None:
    first = start_run(factory, conn, wc.config)
    with pytest.raises(UnfinishedRunError, match="--resume"):
        start_run(factory, conn, wc.config)
    second = start_run(factory, conn, wc.config, abandon_previous=True)
    assert second.run_id != first.run_id
    assert run_summary(factory, first.run_id)["status"] == "stopped"
    assert queued_job_count(conn) == 3  # old jobs dropped, new ones queued


def test_nothing_to_resume(factory, conn, wc) -> None:
    with pytest.raises(NothingToResumeError):
        resume_run(factory, conn, wc.config)


def test_empty_run_finishes_immediately(engine, conn) -> None:
    f = make_session_factory(engine)
    plan = start_run(f, conn, make_config())
    assert plan.items == 0
    assert run_summary(f, plan.run_id)["status"] == "completed"


# ------------------------------------------------------------------ retry DLQ


def test_retry_failed_requeues_dead_letters(factory, conn, wc, handler) -> None:
    handler.script["bad.co.in"] = [PermanentError("down")]
    start_run(factory, conn, wc.config)
    work(conn)

    plan = retry_failed(factory, conn, wc.config)
    assert plan.items == 1 and plan.enqueued == 1
    with session_scope(factory) as s:
        assert DeadLetterRepo(s).count() == 0
        assert Repos(s).websites.get("bad.co.in").status == "new"
    assert SafeJob.fetch("bad_co_in", connection=conn).origin == LOW

    work(conn)
    assert item_states(factory, plan.run_id)["bad.co.in"] == "done"
    assert run_summary(factory, plan.run_id)["status"] == "completed"


def test_success_settles_an_earlier_failure(factory, conn, wc, handler) -> None:
    """Live run: a site that failed once stayed on the failed list after a good crawl."""
    handler.script["bad.co.in"] = [PermanentError("down")]
    start_run(factory, conn, wc.config)
    work(conn)
    with session_scope(factory) as s:
        websites = Repos(s).websites
        websites.set_status(websites.get("bad.co.in").id, "new")
    start_run(factory, conn, wc.config, only=["bad.co.in"])
    work(conn)
    with session_scope(factory) as s:
        assert DeadLetterRepo(s).count() == 0


def test_retry_failed_with_empty_dlq(factory, conn, wc) -> None:
    plan = retry_failed(factory, conn, wc.config)
    assert plan.items == 0
    assert run_summary(factory, plan.run_id)["status"] == "completed"


def test_queues_are_ordered_by_priority(conn) -> None:
    assert [q.name for q in get_queues(conn)] == [HIGH, DEFAULT, LOW]


def test_another_worker_soon_takes_over_the_retries(conn) -> None:
    """RQ lets one worker start the due retries. When it is killed, the next one steps in."""
    first, second = make_worker(conn, simple=True), make_worker(conn, simple=True)
    assert second.maintenance_interval <= 60
    for w in (first, second):
        w.scheduler = RQScheduler(w.queues, connection=conn, interval=1)
        w.scheduler.start = lambda: None  # only who holds the lock matters here
    assert first.scheduler.acquire_locks() and not second.scheduler.acquire_locks()
    for name in first.scheduler._queue_names:  # what Redis does a minute after the kill
        conn.delete(RQScheduler.get_locking_key(name))
    second.last_cleaned_at = utcnow() - timedelta(seconds=61)
    assert second.should_run_maintenance_tasks
    second.run_maintenance_tasks()
    assert second.scheduler.acquired_locks


# ------------------------------------------------------------------------- BUG-06


def test_a_lock_knows_when_it_is_lost(conn) -> None:
    lock = DomainLock(conn, "alpha.com", 0.6)
    assert lock.acquire() and not lock.lost
    lock.keep_alive()
    time.sleep(1.0)
    assert not lock.lost  # renewed in time
    conn.delete("prospector:lock:alpha.com")  # Redis restarted without its data
    time.sleep(0.5)
    assert lock.lost
    lock.release()


def test_a_lock_is_lost_when_redis_stays_away(conn, monkeypatch) -> None:
    lock = DomainLock(conn, "alpha.com", 0.6)
    lock.acquire()
    monkeypatch.setattr(lock._lock, "reacquire", _away)
    lock.keep_alive()
    assert not lock.lost
    time.sleep(0.8)
    assert lock.lost  # by now another worker may have it
    lock.release()


def _away(*_args) -> None:
    raise ConnectionError("Redis is away")
