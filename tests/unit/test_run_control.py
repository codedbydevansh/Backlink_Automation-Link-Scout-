"""Run states: pause, resume, stop, retry, repair after a crash; labels set by hand; settings."""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from prospector.config import AppConfig, ConfigError, CrawlConfig, QueueConfig
from prospector.discovery.providers.base import (
    QuotaExceededError,
    SearchPage,
    SearchProvider,
    SearchResult,
)
from prospector.queue import control, discovery_job
from prospector.queue.checkpoint import RunRepo
from prospector.queue.connection import SafeJob, get_queues
from prospector.queue.control import (
    ActiveRunError,
    RunConflictError,
    RunNotFoundError,
    RunStoppedError,
)
from prospector.queue.jobs import WorkerContext, set_worker_context
from prospector.queue.locks import DomainLock
from prospector.queue.run_state import discovery_lock_name
from prospector.queue.runner import resume_run
from prospector.queue.workers import make_worker
from prospector.storage import app_settings, audit
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import (
    AuditLog,
    RunItem,
    RunStatus,
    Website,
    WorkerHeartbeat,
    utcnow,
)
from prospector.storage.repositories import Repos

SITES = ["alpha.com", "beta.com", "gamma.com", "delta.com"]


class Handler:
    """Stands in for the crawler. ``during[domain]`` runs in the middle of that site."""

    def __init__(self, factory) -> None:
        self.factory = factory
        self.calls: list[str] = []
        self.during: dict = {}

    def __call__(self, domain, run_id, wc) -> str:
        self.calls.append(domain)
        before_page = control.stop_check(self.factory, run_id)
        before_page()
        if domain in self.during:
            self.during[domain](run_id)
        before_page()  # the next page
        with session_scope(self.factory) as s:
            websites = Repos(s).websites
            websites.set_status(websites.get(domain).id, "crawled", crawled_at=utcnow())
        return "crawled"


class Provider(SearchProvider):
    name = "fake"

    def __init__(self, pages=None, fail_at: int | None = None) -> None:
        self.sent: list[str] = []
        self.fail_at = fail_at

    async def search(self, query, page=1) -> SearchPage:
        self.sent.append(query)
        if self.fail_at == len(self.sent):
            raise QuotaExceededError("The daily limit is reached.")
        n = len(self.sent)
        found = [SearchResult(f"https://found{n}{c}.com/") for c in "ab"]
        return SearchPage(found, cost_usd=0.004)


@pytest.fixture
def config() -> AppConfig:
    return AppConfig(
        niches=["seo", "ai"],
        footprints=["write for us"],
        search={"variants": ["phrase"]},
        crawl=CrawlConfig(max_retries=1),
        queue=QueueConfig(retry_intervals=[0], lock_ttl=3),
    )


@pytest.fixture
def factory(engine):
    f = make_session_factory(engine)
    with session_scope(f) as s:
        for d in SITES:
            Repos(s).websites.upsert(d, status="new", niche="seo")
    return f


@pytest.fixture
def handler(factory, conn, config):
    h = Handler(factory)
    set_worker_context(WorkerContext(config, factory, conn, h))
    yield h
    set_worker_context(None)


@pytest.fixture
def provider(monkeypatch) -> Provider:
    p = Provider()
    monkeypatch.setattr(discovery_job, "_provider", lambda wc, pages: p)
    return p


def work(conn) -> None:
    make_worker(conn, simple=True).work(burst=True, with_scheduler=True, logging_level="ERROR")


def status(factory, run_id: str) -> str:
    with session_scope(factory) as s:
        return RunRepo(s).get(run_id).status


def run_of(factory, run_id: str):
    with session_scope(factory) as s:
        run = RunRepo(s).get(run_id)
        s.expunge(run)
        return run


def items(factory, run_id: str) -> dict[str, int]:
    with session_scope(factory) as s:
        return RunRepo(s).counts(run_id)


# ------------------------------------------------------------------------- one run


def test_run_searches_and_crawls(factory, conn, config, handler, provider) -> None:
    run_id = control.request_run(factory, conn, config, pages=1, searches_planned=2)
    assert status(factory, run_id) == "queued"
    work(conn)
    run = run_of(factory, run_id)
    assert (run.status, run.phase, run.searches_used) == ("completed", "crawl", 2)
    assert run.cost_usd == pytest.approx(0.008) and run.message in (None, "")
    assert len(provider.sent) == 2  # one query per niche
    assert sorted(handler.calls) == sorted([*SITES, "found1a.com", "found1b.com",
                                            "found2a.com", "found2b.com"])  # fmt: skip


def test_run_over_some_niches_takes_only_their_sites(factory, conn, config, handler) -> None:
    with session_scope(factory) as s:
        Repos(s).websites.upsert("seed.com", status="new")  # no niche
        Repos(s).websites.upsert("robots.com", status="new", niche="ai")
    control.request_run(factory, conn, config, niches=["ai"])
    work(conn)
    assert handler.calls == ["robots.com"]
    control.request_run(factory, conn, config)  # all niches: also the one without
    work(conn)
    assert sorted(handler.calls[1:]) == sorted([*SITES, "seed.com"])


def test_site_limit_also_saves_searches(factory, conn, config, handler, provider) -> None:
    run_id = control.request_run(factory, conn, config, pages=1, site_limit=5)
    work(conn)
    assert len(handler.calls) == 5  # 4 waiting + 1 found
    assert len(provider.sent) == 1  # the second search was not needed
    assert status(factory, run_id) == "completed"


def test_daily_limit_keeps_what_was_found(factory, conn, config, handler, provider) -> None:
    provider.fail_at = 2
    run_id = control.request_run(factory, conn, config, pages=1)
    work(conn)
    run = run_of(factory, run_id)
    assert run.status == "completed" and "The daily limit is reached." in run.message
    assert "found1a.com" in handler.calls


def test_only_one_active_run_even_from_two_threads(factory, conn, config, engine) -> None:
    results: list[str] = []

    def start() -> None:
        try:
            control.request_run(factory, conn, config, pages=0)
            results.append("started")
        except ActiveRunError:
            results.append("refused")

    if engine.dialect.name == "sqlite":  # one shared in-memory connection: no real threads
        start(), start()
    else:
        threads = [threading.Thread(target=start) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert results.count("started") == 1 and set(results) == {"started", "refused"}


def test_the_database_itself_refuses_a_second_active_run(session) -> None:
    from sqlalchemy.exc import IntegrityError

    from prospector.storage.models import CrawlRun

    session.add(CrawlRun(run_id="a", status="running"))
    session.add(CrawlRun(run_id="old", status="completed"))
    session.flush()
    session.add(CrawlRun(run_id="b", status="paused"))
    with pytest.raises(IntegrityError):
        session.flush()


# ------------------------------------------------------------ pause / resume / stop


def test_pause_finishes_the_current_site(factory, conn, config, handler) -> None:
    seen: list[str] = []

    def pause(run_id: str) -> None:
        control.pause(factory, conn, run_id, actor="Dev")
        control.pause(factory, conn, run_id, actor="Dev")  # clicked twice
        seen.append(status(factory, run_id))

    handler.during["beta.com"] = pause
    run_id = control.request_run(factory, conn, config)
    work(conn)
    assert seen == ["pausing"]  # honest while a site is still being crawled
    assert status(factory, run_id) == "paused"
    assert handler.calls == ["alpha.com", "beta.com"]
    assert items(factory, run_id) == {"done": 2, "pending": 2}

    handler.during.clear()
    control.resume(factory, conn, config, run_id, actor="Dev")
    control.resume(factory, conn, config, run_id, actor="Dev")
    work(conn)
    assert handler.calls == SITES  # every site exactly once
    assert status(factory, run_id) == "completed"
    with session_scope(factory) as s:
        log = [(a.actor, a.action) for a in s.execute(select(AuditLog)).scalars()]
    assert log == [("cli", "run.start"), ("Dev", "run.paused"), ("Dev", "run.resumed")]


def test_pause_while_searching_repeats_no_search(factory, conn, config, handler, provider) -> None:
    run_id = control.request_run(factory, conn, config, pages=1)
    real = provider.search

    async def search(query, page=1):
        result = await real(query, page)
        if len(provider.sent) == 1:
            control.pause(factory, conn, run_id)
            assert status(factory, run_id) == "pausing"  # the paid query is not cut off
        return result

    provider.search = search
    work(conn)
    run = run_of(factory, run_id)
    assert (run.status, run.phase, run.searches_used) == ("paused", "discovery", 1)
    assert handler.calls == []
    control.resume(factory, conn, config, run_id)
    work(conn)
    run = run_of(factory, run_id)
    assert (run.status, run.searches_used) == ("completed", 2)
    assert len(provider.sent) == 2 and len(set(provider.sent)) == 2
    assert len(handler.calls) == 8


def test_stop_ends_between_two_pages(factory, conn, config, handler) -> None:
    handler.during["beta.com"] = lambda run_id: control.stop(factory, conn, run_id)
    run_id = control.request_run(factory, conn, config)
    work(conn)
    assert status(factory, run_id) == "stopped"
    assert items(factory, run_id) == {"done": 1, "stopped": 3}
    with session_scope(factory) as s:
        by = {w.domain: w.status for w in s.execute(select(Website)).scalars()}
    assert by == {"alpha.com": "crawled", "beta.com": "new", "gamma.com": "new", "delta.com": "new"}
    # the rest is picked up by the next run
    handler.during.clear()
    control.request_run(factory, conn, config)
    work(conn)
    assert handler.calls[2:] == ["beta.com", "gamma.com", "delta.com"]


def test_invalid_changes_are_refused(factory, conn, config, handler) -> None:
    run_id = control.request_run(factory, conn, config)
    work(conn)
    assert status(factory, run_id) == "completed"
    for action in (control.pause, control.stop):
        with pytest.raises(RunConflictError, match="completed cannot be"):
            action(factory, conn, run_id)
    with pytest.raises(RunConflictError):
        control.resume(factory, conn, config, run_id)
    with pytest.raises(RunNotFoundError):
        control.pause(factory, conn, "nope")


def test_paused_run_can_be_stopped_at_once(factory, conn, config, handler) -> None:
    run_id = control.request_run(factory, conn, config)
    control.pause(factory, conn, run_id)
    assert status(factory, run_id) == "paused"  # nobody was busy
    control.stop(factory, conn, run_id)
    assert status(factory, run_id) == "stopped"
    work(conn)
    assert handler.calls == []


def test_stop_check_raises_only_when_stopping(factory, conn, config) -> None:
    run_id = control.request_run(factory, conn, config)
    check = control.stop_check(factory, run_id)
    check()
    control.pause(factory, conn, run_id)
    check()  # a pause lets the site finish
    control.stop(factory, conn, run_id)
    with pytest.raises(RunStoppedError):
        check()


# --------------------------------------------------------------- repair after a crash


def _age(factory, seconds: int) -> None:
    with session_scope(factory) as s:
        for item in s.execute(select(RunItem)).scalars():
            item.updated_at = utcnow() - timedelta(seconds=seconds)


def test_all_workers_gone_then_resume(factory, conn, config, handler) -> None:
    run_id = control.request_run(factory, conn, config)
    with session_scope(factory) as s:  # a worker took a site and was killed 2 minutes ago
        wid = Repos(s).websites.get("alpha.com").id
        s.add(WorkerHeartbeat(name="w1", hostname="c1", seen_at=utcnow() - timedelta(seconds=120)))
    assert control.begin_site(factory, run_id, wid) == "go"
    _age(factory, 120)
    with session_scope(factory) as s:
        RunRepo(s).get(run_id).state_changed_at = utcnow() - timedelta(seconds=130)
    conn.flushdb()

    assert control.reconcile(factory, conn, config) == "failed"
    run = run_of(factory, run_id)
    assert "No worker was online" in run.message
    assert control.sync_workers(factory, conn)[0]["online"] is False

    control.resume(factory, conn, config, run_id)
    work(conn)
    assert sorted(handler.calls) == sorted(SITES) and status(factory, run_id) == "completed"


def test_reconcile_leaves_a_healthy_run_alone(factory, conn, config) -> None:
    run_id = control.request_run(factory, conn, config)
    with session_scope(factory) as s:
        wid = Repos(s).websites.get("alpha.com").id
    control.begin_site(factory, run_id, wid)
    _age(factory, 120)
    lock = DomainLock(conn, "alpha.com", 60)  # the worker is alive: it holds the lock
    assert lock.acquire()
    assert control.reconcile(factory, conn, config) is None
    assert status(factory, run_id) == "running" and items(factory, run_id)["running"] == 1
    lock.release()


# --------------------------------------------------------------- re-crawl and retry


def test_recrawl_joins_the_active_run(factory, conn, config, handler) -> None:
    run_id = control.request_run(factory, conn, config)
    work(conn)
    with session_scope(factory) as s:
        ids = [Repos(s).websites.get(d).id for d in ("alpha.com", "beta.com")]
    first, n = control.crawl_sites(factory, conn, config, ids[:1], actor="Dev")
    assert first != run_id and n == 1
    second, n = control.crawl_sites(factory, conn, config, ids[1:], actor="Dev")
    assert (second, n) == (first, 1)  # no second run
    work(conn)
    assert handler.calls == [*SITES, "alpha.com", "beta.com"]
    assert run_of(factory, first).searches_used == 0


def test_retry_takes_only_temporary_failures(factory, conn, config, handler) -> None:
    def fail(run_id: str) -> None:
        raise TimeoutError("slow")

    handler.during["alpha.com"] = fail
    run_id = control.request_run(factory, conn, config)
    work(conn)
    with session_scope(factory) as s:  # a page that is gone: failed, but not worth retrying
        websites = Repos(s).websites
        websites.set_status(websites.get("beta.com").id, "failed", skip_reason="HTTP 404")
    handler.during.clear()
    _, n = control.retry_failures(factory, conn, config, run_id=run_id, actor="Dev")
    assert n == 1
    work(conn)
    assert handler.calls.count("beta.com") == 1 and handler.calls[-1] == "alpha.com"
    with pytest.raises(RunConflictError, match="no temporary failures"):
        control.retry_failures(factory, conn, config, actor="Dev")


def test_excluded_sites_are_never_crawled(factory, conn, config, handler) -> None:
    with session_scope(factory) as s:
        site = Repos(s).websites.get("alpha.com")
        site.excluded = True
        wid = site.id
    control.request_run(factory, conn, config)
    work(conn)
    assert "alpha.com" not in handler.calls
    with pytest.raises(RunConflictError, match="excluded"):
        control.crawl_sites(factory, conn, config, [wid], actor="Dev")


# --------------------------------------------------------------- labels set by hand


def _classify(repos: Repos, wid: int, label: str, confidence: float) -> None:
    repos.link_policies.save_classification(
        wid, final_label=label, confidence=confidence, needs_review=confidence < 0.6
    )


def test_label_set_by_hand_survives_and_a_contradiction_returns_to_review(repos: Repos) -> None:
    wid = repos.websites.upsert("mine.com", status="crawled")
    _classify(repos, wid, "dofollow", 0.5)
    repos.link_policies.apply_review(wid, "nofollow", "read the page", actor="Dev")
    p = repos.link_policies.get(wid)
    assert (p.final_label, p.auto_label, p.manual_label, p.manual_by) == (
        "nofollow", "dofollow", "nofollow", "Dev",
    )  # fmt: skip
    assert not p.needs_review

    _classify(repos, wid, "nofollow", 0.9)  # agrees
    assert not repos.link_policies.get(wid).needs_review
    _classify(repos, wid, "unknown", 0.0)  # no evidence contradicts nobody
    assert not repos.link_policies.get(wid).needs_review
    _classify(repos, wid, "dofollow", 0.9)  # contradicts: keep mine, ask again
    p = repos.link_policies.get(wid)
    assert (p.final_label, p.confidence, p.auto_label, p.needs_review) == (
        "nofollow", 1.0, "dofollow", True,
    )  # fmt: skip


def test_undo_puts_back_exactly_what_was_there(repos: Repos) -> None:
    wid = repos.websites.upsert("undo.com", status="crawled")
    _classify(repos, wid, "mixed", 0.5)
    repos.link_policies.apply_review(wid, "dofollow", "first", actor="Dev")
    repos.link_policies.apply_review(wid, "nofollow", "second", actor="Dev")
    assert repos.link_policies.undo_review(wid, actor="Dev") is True
    assert repos.link_policies.undo_review(wid, actor="Dev") is False  # clicked twice
    p = repos.link_policies.get(wid)
    assert (p.final_label, p.manual_label, p.review_note) == ("dofollow", "dofollow", "first")
    entries = audit.for_target(repos.session, "site", wid)
    assert [e.action for e in entries] == ["label.undo", "label.set", "label.set"]
    assert entries[1].old["final_label"] == "dofollow" and entries[1].new == {"label": "nofollow"}

    other = repos.websites.upsert("fresh.com", status="crawled")
    _classify(repos, other, "mixed", 0.5)
    assert repos.link_policies.undo_review(other) is False
    repos.link_policies.apply_review(other, "unknown")
    repos.link_policies.undo_review(other)
    p = repos.link_policies.get(other)
    assert (p.final_label, p.confidence, p.manual_label, p.reviewed_at) == (
        "mixed",
        0.5,
        None,
        None,
    )


# ------------------------------------------------------------------------ settings


def test_settings_store_only_differences(session, config) -> None:
    new = app_settings.save_changes(
        session, config, {"niches": ["seo", "travel"], "crawl": {"max_retries": 2}}, actor="Dev"
    )
    assert new.niches == ["seo", "travel"] and new.crawl.max_retries == 2
    saved = app_settings.get_value(session, "config")
    assert saved == {"niches": ["seo", "travel"], "crawl": {"max_retries": 2}}
    # back to the file's value: the difference disappears
    app_settings.save_changes(session, config, {"niches": config.niches}, actor="Dev")
    assert app_settings.get_value(session, "config") == {"crawl": {"max_retries": 2}}
    assert app_settings.effective_config(config, saved).niches == ["seo", "travel"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"crawl": {"min_delay": 0.5}}, "cannot be below 2 seconds"),
        ({"crawl": {"min_delay": 9}}, "must be >= crawl.min_delay"),
        ({"crawl": {"max_crawl_delay": 0}}, "cannot be changed here"),
        ({"alerts": {}}, "cannot be changed here"),
        ({"niches": []}, "niches"),
        ({"schedule": {"run_at": "25:00"}}, "HH:MM"),
    ],
)
def test_bad_settings_are_refused(session, config, changes, message) -> None:
    with pytest.raises(ConfigError, match=message):
        app_settings.save_changes(session, config, changes, actor="Dev")
    assert app_settings.get_value(session, "config") == {}


def test_cli_uses_the_saved_settings(tmp_path, monkeypatch) -> None:
    import yaml

    from prospector.config import AppContext
    from prospector.storage import migrate
    from prospector.storage.db import make_engine

    url = f"sqlite:///{(tmp_path / 'c.db').as_posix()}"
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"niches": ["a"], "footprints": ["x"]}))
    monkeypatch.setenv("DATABASE_URL", url)
    assert AppContext().config.niches == ["a"]  # no database yet
    migrate.upgrade(url)
    ctx = AppContext()
    with session_scope(make_session_factory(make_engine(url))) as s:
        app_settings.save_changes(s, ctx.file_config, {"niches": ["b"]}, actor="Dev")
    assert AppContext().config.niches == ["b"] and AppContext().file_config.niches == ["a"]


def test_a_stopped_worker_is_forgotten_and_a_killed_one_shown(factory, conn) -> None:
    stopped, killed = make_worker(conn, simple=True), make_worker(conn, simple=True)
    stopped.hostname, killed.hostname = "container-1", "container-2"
    for w in (stopped, killed):
        w.register_birth()
        w.heartbeat()
    assert [w["online"] for w in control.sync_workers(factory, conn)] == [True, True]
    stopped.teardown()  # what a normal stop or an update of the containers does
    conn.delete(killed.key)  # what Redis does some time after a kill; there is no goodbye
    conn.srem("rq:workers", killed.key)
    left = control.sync_workers(factory, conn)
    assert [(w["name"], w["online"]) for w in left] == [(killed.name, False)]


# ------------------------------------------------------------------------- BUG-05


def _many_sites(factory, n: int) -> None:
    with session_scope(factory) as s:
        s.add_all([Website(domain=f"many-{i}.com", status="new") for i in range(n)])


def test_a_large_run_starts_at_once_and_a_worker_queues_the_rest(
    factory, conn, config, handler, monkeypatch
) -> None:
    monkeypatch.setattr(control, "AT_ONCE", 5)
    _many_sites(factory, 230)
    asked = []
    real = control.enqueue_domain

    def watched(*args, **kwargs) -> bool:
        asked.append(args[1])
        return real(*args, **kwargs)

    monkeypatch.setattr(control, "enqueue_domain", watched)
    run_id = control.request_run(factory, conn, config)
    assert len(asked) == 5  # the caller waits for these only
    with session_scope(factory) as s:
        run = RunRepo(s).get(run_id)
        total = run.total
        assert total >= 230 and run.status in ("queued", "running")
    work(conn)
    assert len(set(handler.calls)) == len(handler.calls) == total  # each site once
    with session_scope(factory) as s:
        assert RunRepo(s).get(run_id).status == "completed"


def test_a_paused_run_is_not_fed(factory, conn, config, monkeypatch) -> None:
    monkeypatch.setattr(control, "AT_ONCE", 5)
    _many_sites(factory, 230)
    run_id = control.request_run(factory, conn, config)
    control.pause(factory, conn, run_id)
    assert control.feed(factory, conn, config, run_id) == 0
    control.resume(factory, conn, config, run_id)
    assert control.feed(factory, conn, config, run_id) >= 225


def test_adding_many_items_is_one_statement_and_keeps_known_ones(factory) -> None:
    _many_sites(factory, 2500)
    with session_scope(factory) as s:
        run = control.create_run(s, status=RunStatus.QUEUED)
        ids = list(s.execute(select(Website.id)).scalars())
        runs = RunRepo(s)
        runs.add_items(run.run_id, ids[:10])
        s.execute(update(RunItem).values(state="done"))
        started = time.perf_counter()
        runs.add_items(run.run_id, [*ids, *ids])
        assert time.perf_counter() - started < 5
        assert runs.get(run.run_id).total == len(ids)
        done = select(func.count()).select_from(RunItem).where(RunItem.state == "done")
        assert s.execute(done).scalar_one() == 10  # untouched


# ----------------------------------------------- resume from the command line (issue 7)


def jobs(conn) -> list[str]:
    ids = [i for q in get_queues(conn) for i in q.job_ids]
    return sorted(SafeJob.fetch(i, connection=conn).func_name.rsplit(".", 1)[-1] for i in ids)


def lose_everything(conn) -> None:
    """Redis starts again without its data."""
    conn.flushdb()


@pytest.mark.parametrize("paused", [False, True])
def test_resume_starts_a_lost_search_again(
    factory, conn, config, handler, provider, paused
) -> None:
    with session_scope(factory) as s:  # no site is waiting: the search is all there is
        s.query(Website).delete()
    run_id = control.request_run(factory, conn, config, pages=1)
    if paused:
        control.pause(factory, conn, run_id)
    lose_everything(conn)
    plan = resume_run(factory, conn, config)
    assert (plan.run_id, plan.items, plan.searching) == (run_id, 0, True)
    run = run_of(factory, run_id)
    assert run.status in ("queued", "running") and run.phase == "discovery"
    assert jobs(conn) == ["run_discovery"]
    work(conn)
    run = run_of(factory, run_id)
    assert (run.status, run.phase, run.searches_used) == ("completed", "crawl", 2)
    assert len(handler.calls) == 4  # the sites that the search found


def test_resume_queues_the_search_and_the_waiting_sites(
    factory, conn, config, handler, provider
) -> None:
    run_id = control.request_run(factory, conn, config, pages=1)
    lose_everything(conn)
    plan = resume_run(factory, conn, config)
    assert plan.items == 4 and jobs(conn) == ["process_domain"] * 4 + ["run_discovery"]
    work(conn)
    assert status(factory, run_id) == "completed" and len(handler.calls) == 8
    assert len(provider.sent) == 2


def test_resume_leaves_a_search_alone_that_is_running(factory, conn, config, provider) -> None:
    run_id = control.request_run(factory, conn, config, pages=1)
    lose_everything(conn)
    lock = DomainLock(conn, discovery_lock_name(run_id), 3)
    assert lock.acquire()
    lock.keep_alive()  # a worker is at it
    try:
        assert resume_run(factory, conn, config).searching
        assert "run_discovery" not in jobs(conn)
    finally:
        lock.release()
    assert status(factory, run_id) != "completed"


def test_resume_after_the_searching_worker_was_killed(factory, conn, config, provider) -> None:
    run_id = control.request_run(factory, conn, config, pages=1)
    lose_everything(conn)
    # killed a moment ago: its lock is still there, but nobody renews it
    assert DomainLock(conn, discovery_lock_name(run_id), 1).acquire()
    resume_run(factory, conn, config)
    assert "run_discovery" in jobs(conn)


def test_resume_searches_only_in_the_search_phase(factory, conn, config, handler, provider) -> None:
    run_id = control.request_run(factory, conn, config)  # no search was asked for
    lose_everything(conn)
    assert resume_run(factory, conn, config).searching is False
    assert jobs(conn) == ["process_domain"] * 4
    work(conn)
    assert status(factory, run_id) == "completed" and provider.sent == []


def test_the_daily_limit_ends_the_search_not_the_run(
    factory, conn, config, handler, provider
) -> None:
    """Issue 10: what was found is crawled, and the message says why the rest did not run."""
    search = config.search.model_copy(update={"daily_budget": 1})
    config = config.model_copy(update={"search": search})
    set_worker_context(WorkerContext(config, factory, conn, handler))
    run_id = control.request_run(factory, conn, config, pages=1)
    work(conn)
    run = run_of(factory, run_id)
    assert (run.status, run.searches_used) == ("completed", 1) and len(handler.calls) == 6
    assert run.message == "Some searches did not run: today's limit of 1 searches is used up."


@pytest.mark.parametrize("pages", [0, 1])
def test_a_run_whose_first_jobs_were_lost_is_repaired(
    factory, conn, config, handler, provider, pages
) -> None:
    """Nobody had started on it yet: it would say "queued" for ever (see issue 7)."""
    run_id = control.request_run(factory, conn, config, pages=pages)
    lose_everything(conn)
    make_worker(conn, simple=True).register_birth()  # somebody is there to do it
    control.reconcile(factory, conn, config)
    assert jobs(conn) == []  # just asked for: its jobs may be on their way
    control.reconcile(factory, conn, config, now=utcnow() + timedelta(seconds=30))
    assert ("run_discovery" in jobs(conn)) is bool(pages) and len(jobs(conn)) == 4 + pages
    work(conn)
    assert status(factory, run_id) == "completed"
