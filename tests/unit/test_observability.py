"""Observability: JSON logs, crawl_log stages, Prometheus metrics, Sentry, webhook alerts."""

from __future__ import annotations

import io
import json
import logging

import fakeredis
import httpx
import pytest
import respx
import structlog
from prometheus_client import generate_latest
from sqlalchemy import select

from prospector.config import AlertsConfig, AppConfig, CrawlConfig, QueueConfig
from prospector.observability import alerts
from prospector.observability.logging import configure_logging, log_context
from prospector.observability.metrics import ProspectorCollector, make_registry
from prospector.observability.sentry import _scrub, init_sentry
from prospector.queue.checkpoint import RunRepo
from prospector.queue.enqueue import enqueue_domain
from prospector.queue.jobs import PermanentError, WorkerContext, set_worker_context
from prospector.queue.run_state import settle
from prospector.queue.runner import start_run
from prospector.queue.workers import make_worker
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import CrawlLog, RunStatus
from prospector.storage.repositories import Repos

DISCORD = "https://discord.com/api/webhooks/123/secret-token"
SLACK = "https://hooks.slack.com/services/T0/B0/secret"


# -------------------------------------------------------------------- logging


@pytest.fixture
def log_stream():
    # a queue worker run by an earlier test leaves its own log level behind
    logging.getLogger("rq.worker").setLevel(logging.NOTSET)
    stream = io.StringIO()
    configure_logging("json", "INFO", stream=stream)
    yield stream
    configure_logging("json", "INFO", stream=io.StringIO())  # detach from this buffer


def _lines(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_json_logs_carry_run_id_and_domain(log_stream) -> None:
    log = structlog.get_logger("prospector.test")
    log.info("outside")
    with log_context(run_id="run-1", domain="alpha.com"):
        log.info("inside", pages=3)
        logging.getLogger("rq.worker").warning("stdlib line")  # third-party loggers too
    out = _lines(log_stream)
    assert [e["event"] for e in out] == ["outside", "inside", "stdlib line"]
    assert all({"run_id", "domain", "timestamp", "level"} <= set(e) for e in out)
    assert (out[0]["run_id"], out[0]["domain"]) == (None, None)
    assert out[1] == {**out[1], "run_id": "run-1", "domain": "alpha.com", "pages": 3}
    assert out[2]["domain"] == "alpha.com" and out[2]["level"] == "warning"


def test_secret_looking_fields_are_masked(log_stream) -> None:
    structlog.get_logger().info("x", api_key="abc", sentry_dsn="https://k@s.io/1", query="ok")
    [event] = _lines(log_stream)
    assert event["api_key"] == "***" and event["sentry_dsn"] == "***" and event["query"] == "ok"


def test_log_level_and_console_format() -> None:
    stream = io.StringIO()
    configure_logging("console", "WARNING", stream=stream)
    try:
        log = structlog.get_logger()
        log.info("hidden")
        log.warning("shown", domain="a.com")
        text = stream.getvalue()
        assert "hidden" not in text and "shown" in text and "a.com" in text
    finally:
        configure_logging("json", "INFO", stream=io.StringIO())


# ---------------------------------------------------------------------- sentry


class FakeSdk:
    def __init__(self) -> None:
        self.kwargs: dict | None = None

    def init(self, **kwargs) -> None:
        self.kwargs = kwargs


def test_sentry_only_with_dsn() -> None:
    sdk = FakeSdk()
    assert init_sentry(None, sdk=sdk) is False and sdk.kwargs is None
    assert init_sentry("https://key@o1.ingest.sentry.io/1", sdk=sdk) is True
    assert sdk.kwargs["before_send"] is _scrub


def test_real_sentry_sdk_accepts_our_options_and_hides_the_key() -> None:
    """A stand-in SDK accepted options that the installed one rejects with a TypeError."""
    import httpx
    import respx
    import sentry_sdk

    events: list = []

    class MemoryTransport(sentry_sdk.transport.Transport):
        def capture_envelope(self, envelope) -> None:
            events.append(envelope.get_event())

    class Sdk:
        @staticmethod
        def init(**options) -> None:
            sentry_sdk.init(transport=MemoryTransport, **options)

    key = "k" * 8 + "-secret"
    try:
        assert init_sentry("https://public@o1.ingest.sentry.io/1", sdk=Sdk)
        with respx.mock:
            respx.get("https://serpapi.com/search.json").respond(json={})
            agent = {"User-Agent": "Bot (+contact: owner@corp.com)"}
            httpx.get("https://serpapi.com/search.json", params={"api_key": key}, headers=agent)
        try:
            raise RuntimeError("boom")
        except RuntimeError as exc:
            sentry_sdk.capture_exception(exc)
    finally:
        sentry_sdk.init()  # off again for the other tests
    assert events and "boom" in str(events)
    assert key not in str(events) and "owner@corp.com" not in str(events[0].get("breadcrumbs"))


def test_sentry_scrubs_secrets() -> None:
    event = {
        "extra": {"serpapi_key": "abc", "domain": "a.com", "nested": {"Authorization": "x"}},
        "request": {"headers": {"Cookie": "c", "Accept": "*/*"}},
        "message": "kept",
    }
    out = _scrub(event, {})
    assert out["extra"] == {
        "serpapi_key": "***",
        "domain": "a.com",
        "nested": {"Authorization": "***"},
    }
    assert out["request"]["headers"] == {"Cookie": "***", "Accept": "*/*"}
    assert out["message"] == "kept"


# ---------------------------------------------------------------------- alerts


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        (DISCORD, "discord"),
        ("https://discordapp.com/api/webhooks/1/x", "discord"),
        (SLACK, "slack"),
    ],
)
def test_webhook_kind(url, kind) -> None:
    assert alerts.webhook_kind(url) == kind


@pytest.mark.parametrize(
    "url",
    [
        "http://discord.com/api/webhooks/1/x",  # not https
        "https://discord.com/channels/1/2",  # not a webhook path
        "https://evil.example/api/webhooks/1/x",
        "https://hooks.slack.com.evil.example/services/x",
        "https://some-crawled-site.com/contact",
    ],
)
def test_webhook_refuses_other_targets(url) -> None:
    with pytest.raises(alerts.WebhookError):
        alerts.webhook_kind(url)


@respx.mock
def test_send_discord_and_slack_payloads() -> None:
    d = respx.post(DISCORD).mock(return_value=httpx.Response(204))
    s = respx.post(SLACK).mock(return_value=httpx.Response(200))
    assert alerts.send_alert(DISCORD, "hello") is True
    assert alerts.send_alert(SLACK, "x" * 5000) is True
    assert json.loads(d.calls.last.request.content) == {"content": "hello"}
    sent = json.loads(s.calls.last.request.content)["text"]
    assert len(sent) == alerts.MAX_TEXT and sent.endswith("…")


@respx.mock
def test_send_alert_never_raises_or_leaks_url(log_stream) -> None:
    respx.post(DISCORD).mock(return_value=httpx.Response(500))
    assert alerts.send_alert(DISCORD, "x") is False
    assert alerts.send_alert("https://evil.example/hook", "x") is False  # no request made
    assert alerts.send_alert(None, "x") is False
    assert "secret-token" not in log_stream.getvalue()
    assert len(respx.calls) == 1


# ------------------------------------------------- runs: alerts + crawl_log stages

DOMAINS = ["a1.com", "a2.com", "a3.com", "a4.com"]


class Handler:
    def __init__(self, dead: set[str] | None = None) -> None:
        self.dead = dead or set()

    def __call__(self, domain, run_id, ctx):
        if domain in self.dead:
            raise PermanentError("gone")
        return "crawled: ok"


@pytest.fixture
def conn():
    return fakeredis.FakeStrictRedis(server=fakeredis.FakeServer())


def _setup(engine, conn, handler, **alert_cfg) -> WorkerContext:
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        for d in DOMAINS:
            Repos(s).websites.upsert(d, status="new")
    cfg = AppConfig(
        niches=["seo"],
        footprints=["x"],
        crawl=CrawlConfig(max_retries=0),
        queue=QueueConfig(retry_intervals=[0]),
        alerts=AlertsConfig(**alert_cfg),
    )
    ctx = WorkerContext(cfg, factory, conn, handler, alert_webhook_url=DISCORD)
    set_worker_context(ctx)
    return ctx


def _work(conn) -> None:
    make_worker(conn, simple=True).work(burst=True, with_scheduler=True, logging_level="ERROR")


@pytest.fixture(autouse=True)
def _reset_context():
    yield
    set_worker_context(None)


@respx.mock
def test_run_finished_alert_sent_once(engine, conn) -> None:
    hook = respx.post(DISCORD).mock(return_value=httpx.Response(204))
    wc = _setup(engine, conn, Handler(dead={"a4.com"}), error_rate_threshold=None)
    plan = start_run(wc.session_factory, conn, wc.config)
    _work(conn)

    assert hook.call_count == 1
    text = json.loads(hook.calls.last.request.content)["content"]
    assert text.startswith(f"Prospector run {plan.run_id} finished")
    assert "4 sites" in text and "Errors: 1 dead (25%)" in text

    with session_scope(wc.session_factory) as s:
        rows = s.execute(select(CrawlLog).where(CrawlLog.stage == "job")).scalars().all()
        outcome = {Repos(s).websites.get_by_id(r.website_id).domain: r.status for r in rows}
        assert outcome == {"a1.com": "ok", "a2.com": "ok", "a3.com": "ok", "a4.com": "error"}
        assert all(r.run_id == plan.run_id and r.duration_ms is not None for r in rows)
        dead_row = next(r for r in rows if r.status == "error")
        assert dead_row.error == "PermanentError: gone"


@respx.mock
def test_error_rate_alert_once_per_run(engine, conn) -> None:
    hook = respx.post(DISCORD).mock(return_value=httpx.Response(204))
    wc = _setup(engine, conn, Handler(dead={"a1.com", "a2.com", "a3.com"}),
                on_run_finish=False, error_rate_threshold=0.5, min_items=2)  # fmt: skip
    start_run(wc.session_factory, conn, wc.config)
    _work(conn)
    texts = [json.loads(c.request.content)["content"] for c in hook.calls]
    assert len(texts) == 1 and "error rate" in texts[0] and "passed 50%" in texts[0]


@respx.mock
def test_no_alerts_without_webhook(engine, conn) -> None:
    wc = _setup(engine, conn, Handler(dead={"a1.com"}))
    wc.alert_webhook_url = None
    start_run(wc.session_factory, conn, wc.config)
    _work(conn)
    assert len(respx.calls) == 0


def test_a_run_completes_exactly_once(engine, conn) -> None:
    """The "run finished" alert depends on it."""
    wc = _setup(engine, conn, Handler())
    with session_scope(wc.session_factory) as s:
        run_id = RunRepo(s).create().run_id
    assert settle(wc.session_factory, conn, run_id) == RunStatus.COMPLETED
    assert settle(wc.session_factory, conn, run_id) is None  # second caller: already closed


def test_retrying_job_is_logged(engine, conn) -> None:
    class Flaky:
        calls = 0

        def __call__(self, domain, run_id, ctx):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("timeout")
            return "ok"

    wc = _setup(engine, conn, Flaky())
    wc.config = wc.config.model_copy(update={"crawl": CrawlConfig(max_retries=1)})
    with session_scope(wc.session_factory) as s:
        run = RunRepo(s).create()
        RunRepo(s).add_items(run.run_id, [Repos(s).websites.get("a1.com").id])
        run_id = run.run_id
    enqueue_domain(conn, "a1.com", run_id, wc.config)
    _work(conn)
    with session_scope(wc.session_factory) as s:
        rows = s.execute(select(CrawlLog.status, CrawlLog.error).where(CrawlLog.stage == "job"))
        assert list(rows) == [("retrying", "RuntimeError: timeout"), ("ok", None)]


# --------------------------------------------------------------------- metrics


def _metrics(engine, conn=None, **kw) -> str:
    return generate_latest(make_registry(make_session_factory(engine), conn, **kw)).decode()


def test_metrics_from_database_and_redis(engine, conn) -> None:
    f = make_session_factory(engine)
    with session_scope(f) as s:
        r = Repos(s)
        a = r.websites.upsert("a.com", status="crawled")
        r.websites.upsert("b.com", status="failed")
        r.websites.upsert("c.com", status="new")
        r.link_policies.upsert(a, final_label="mixed", confidence=0.5, needs_review=True)
        for stage, status in [("homepage", "ok"), ("homepage", "ok"), ("article", "http_error"),
                              ("robots", "robots_unreachable"), ("extract", "ok"),
                              ("job", "error")]:  # fmt: skip
            r.crawl_log.add(stage=stage, status=status, website_id=a)
    cfg = AppConfig(niches=["x"], footprints=["y"])
    for d in ("q1.com", "q2.com"):
        enqueue_domain(conn, d, "run-m", cfg)

    text = _metrics(engine, conn)
    assert 'prospector_pages_fetched_total{stage="homepage",status="ok"} 2.0' in text
    assert 'prospector_pages_fetched_total{stage="article",status="http_error"} 1.0' in text
    assert 'stage="extract"' not in text.split("prospector_errors")[0]  # not a fetch
    assert 'prospector_errors_total{stage="article"} 1.0' in text
    assert 'prospector_errors_total{stage="robots"} 1.0' in text
    assert 'prospector_errors_total{stage="job"} 1.0' in text
    assert 'prospector_sites{status="crawled"} 1.0' in text
    assert 'prospector_sites{status="blocked"} 0.0' in text
    assert 'prospector_link_labels{label="mixed"} 1.0' in text
    assert 'prospector_queue_length{queue="prospector-default"} 2.0' in text
    assert "prospector_review_queue 1.0" in text
    assert "prospector_dead_letters 0.0" in text
    assert "prospector_scrape_errors_total 0.0" in text


def test_metrics_cache_and_db_failure(engine) -> None:
    t = [0.0]
    collector = ProspectorCollector(
        make_session_factory(engine), cache_seconds=10, clock=lambda: t[0]
    )
    list(collector.collect())
    first = collector._cache
    t[0] = 5
    list(collector.collect())
    assert collector._cache is first  # served from cache

    engine.dispose()
    broken = ProspectorCollector(lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    names = [m.name for m in broken.collect()]
    assert names == ["prospector_scrape_errors"] and broken.scrape_errors == 1
