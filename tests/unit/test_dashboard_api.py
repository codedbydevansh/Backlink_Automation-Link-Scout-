"""The dashboard's API: security, runs, sites, labels, export, settings, live updates, demo."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from prospector.config import (
    KEPT_ELSEWHERE,
    AppConfig,
    AppContext,
    ConfigError,
    CrawlConfig,
    QueueConfig,
    Settings,
)
from prospector.dashboard import security
from prospector.dashboard.app import create_app
from prospector.dashboard.openapi import schema
from prospector.dashboard.security import check_address
from prospector.outputs.stats import collect_stats
from prospector.queue import control, discovery_job, planning
from prospector.queue.jobs import WorkerContext, set_worker_context
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import (
    AuditLog,
    CrawlRun,
    DeadLetter,
    LinkPolicy,
    RunItem,
    SampleArticle,
    SiteNumbers,
    Website,
)
from prospector.storage.repositories import Repos

from .test_run_control import Handler, Provider, work

HOST = "http://localhost:8700"
SAME_SITE = {"origin": HOST, "x-waypost": "1"}
SECRETS = {
    "dataforseo_login": "login-value-1",
    "dataforseo_password": "password-value-2",
    "serpapi_key": "serpapi-value-3",
    "sentry_dsn": "sentry-value-4",
    "alert_webhook_url": "https://hooks.example/value-5",
    "dashboard_password": None,
}


@pytest.fixture
def config() -> AppConfig:
    return AppConfig(
        niches=["seo", "ai"],
        footprints=["write for us"],
        search={"variants": ["phrase"], "monthly_budget": 10},
        crawl=CrawlConfig(max_retries=1),
        queue=QueueConfig(retry_intervals=[0], lock_ttl=3),
    )


def make_settings(**more) -> Settings:
    values = {**SECRETS, "user_agent_contact_email": "contact@mail.example", **more}
    return Settings(database_url="sqlite://", _env_file=None, **values)


def add_site(s, domain, *, status="new", niche="seo", label=None, confidence=0.9, **more) -> int:
    site_id = Repos(s).websites.upsert(domain, status=status, niche=niche, **more)
    if label:
        s.add(
            LinkPolicy(
                website_id=site_id, final_label=label, auto_label=label, confidence=confidence,
                auto_confidence=confidence, stated_policy="not_mentioned", observed_dofollow=8,
                observed_nofollow=1, raw_dofollow=9, raw_nofollow=1, observed_ratio=0.89,
                needs_review=confidence < 0.6,
            )
        )  # fmt: skip
    s.flush()
    return site_id


@pytest.fixture
def factory(engine):
    f = make_session_factory(engine)
    with session_scope(f) as s:
        good = add_site(s, "good.com", status="crawled", label="dofollow")
        add_site(s, "mixed.com", status="crawled", label="mixed", confidence=0.5, niche="ai")
        add_site(s, "blank.com", status="crawled", label="unknown", confidence=0.0)
        add_site(s, "new1.com")
        add_site(s, "new2.com", niche="ai")
        add_site(s, "skipped.com", status="skipped", skip_reason="robots.txt disallows /")
        add_site(s, "failed.com", status="failed")
        Repos(s).contacts.upsert(good, "email", "editor@good.com", "https://good.com/contact")
    return f


@pytest.fixture
def make_client(factory, conn, config):
    def build(*, demo=False, web=None, cfg=None, **settings) -> TestClient:
        ctx = AppContext(settings=make_settings(**settings), config=cfg or config)
        app = create_app(
            ctx, factory, conn, demo=demo, web=web or Path("no-frontend"), background=False
        )
        return TestClient(app, base_url=HOST, headers=SAME_SITE)

    return build


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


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
    monkeypatch.setattr(planning, "make_provider", lambda ctx, **kw: p)
    return p


def ids(client, **params) -> set[str]:
    return {r["domain"] for r in client.get("/api/sites", params=params).json()["rows"]}


# ------------------------------------------------------------------------ security


def test_there_is_no_route_for_email_forms_or_ignoring_robots() -> None:
    """The complete list. A new route must be added here on purpose."""
    changing = {
        f"{method.upper()} {path}"
        for path, methods in schema()["paths"].items()
        for method in methods
        if method != "get"
    }
    assert changing == {
        "POST /api/login",
        "POST /api/logout",
        "POST /api/sites/export",
        "POST /api/sites/bulk",
        "POST /api/sites/{site_id}/label",
        "POST /api/sites/{site_id}/label/undo",
        "POST /api/runs/estimate",
        "POST /api/runs",
        "POST /api/runs/{run_id}/pause",
        "POST /api/runs/{run_id}/resume",
        "POST /api/runs/{run_id}/stop",
        "POST /api/runs/{run_id}/retry",
        "POST /api/numbers",
        "PUT /api/settings",
        "POST /api/settings/seeds/preview",
        "POST /api/settings/seeds",
        "POST /api/views",
        "DELETE /api/views/{view_id}",
    }
    text = json.dumps(schema()).lower()
    assert "send_email" not in text and "submit_form" not in text and "ignore_robots" not in text


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "https://evil.example"},
        {"origin": "null"},
        {"origin": ""},
        {"origin": "http://localhost:9999"},  # another program on this computer
        {"x-waypost": ""},
    ],
)
def test_changing_requests_from_elsewhere_are_refused(client, factory, headers) -> None:
    body = {"niches": ["seo"], "pages": 0}
    answer = client.post("/api/runs", json=body, headers=headers)
    assert answer.status_code == 403
    with session_scope(factory) as s:
        assert s.execute(select(CrawlRun)).first() is None


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_an_unknown_host_name_is_refused(client, method) -> None:
    headers = {"host": "evil.example:8700", "origin": "http://evil.example:8700"}
    assert client.request(method, "/api/overview", headers=headers).status_code == 400


def test_more_host_names_can_be_allowed(make_client) -> None:
    client = make_client(dashboard_allowed_hosts="seo-box.lan")
    assert client.get("/api/session", headers={"host": "seo-box.lan:8700"}).status_code == 200
    assert client.get("/api/session", headers={"host": "other.lan"}).status_code == 400


def test_other_addresses_need_a_login() -> None:
    for host in ("127.0.0.1", "localhost", "::1"):
        check_address(host, password=None, published_locally=False)
    for host in ("0.0.0.0", "192.168.1.5", "::"):
        with pytest.raises(ConfigError, match="DASHBOARD_PASSWORD"):
            check_address(host, password=None, published_locally=False)
        check_address(host, password="x", published_locally=False)
    check_address("0.0.0.0", password=None, published_locally=True)


def test_login(make_client) -> None:
    client = make_client(dashboard_password="a-test-password")
    assert client.get("/api/session").json()["login_required"] is True
    for path in ("/api/overview", "/api/sites", "/api/events", "/api/settings"):
        assert client.get(path).status_code == 401
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    answer = client.post("/api/login", json={"password": "a-test-password"})
    assert answer.status_code == 200
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/overview").status_code == 200
    assert client.post("/api/logout").json()["logged_in"] is False
    assert client.get("/api/overview").status_code == 401
    client.cookies.set("waypost_session", "9999999999.forged")
    assert client.get("/api/overview").status_code == 401


def test_answers_carry_security_headers(client) -> None:
    headers = client.get("/api/session").headers
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"


def test_a_very_large_request_is_refused(client) -> None:
    big = "x" * (3 * 1024 * 1024)
    assert client.post("/api/views", content=big).status_code == 413


def test_keys_never_leave_the_server(client, factory) -> None:
    pages = [p for p, m in schema()["paths"].items() if "get" in m]
    with session_scope(factory) as s:
        site = s.execute(select(Website.id)).scalars().first()
    seen = ""
    for path in pages:
        answer = client.get(path.replace("{site_id}", str(site)).replace("{run_id}", "none"))
        seen += answer.text + str(answer.headers)
    seen += client.put("/api/settings", json={"name": "Dev"}).text
    for secret in [v for v in SECRETS.values() if v] + ["contact@mail.example"]:
        assert secret not in seen
    keys = {k["name"]: k["configured"] for k in client.get("/api/settings").json()["keys"]}
    assert keys["DataForSEO login"] is True and keys["SerpApi key"] is True


def test_missing_keys_are_shown_as_missing(make_client) -> None:
    client = make_client(dataforseo_password=None, serpapi_key=None)
    keys = {k["name"]: k["configured"] for k in client.get("/api/settings").json()["keys"]}
    assert keys["DataForSEO login"] is False and keys["SerpApi key"] is False


# ---------------------------------------------------------------------------- runs


def start(client, **more) -> dict:
    answer = client.post("/api/runs", json={"niches": ["seo", "ai"], "pages": 0, **more})
    assert answer.status_code == 201, answer.text
    return answer.json()


def test_start_pause_resume_stop(client, conn, handler) -> None:
    run = start(client)
    run_id = run["run_id"]
    assert (run["status"], run["total"], run["can_pause"]) == ("queued", 2, True)

    handler.during["new1.com"] = lambda r: client.post(f"/api/runs/{r}/pause")
    work(conn)
    run = client.get(f"/api/runs/{run_id}").json()["run"]
    assert (run["status"], run["finished"], run["can_resume"]) == ("paused", 1, True)

    handler.during = {"new2.com": lambda r: client.post(f"/api/runs/{r}/stop")}
    assert client.post(f"/api/runs/{run_id}/resume").json()["status"] == "running"
    work(conn)
    run = client.get(f"/api/runs/{run_id}").json()["run"]
    assert (run["status"], run["crawled"], run["can_resume"]) == ("stopped", 1, False)
    with session_scope(client.app.state.live.factory) as s:
        actions = list(s.execute(select(AuditLog.action).order_by(AuditLog.id)).scalars())
    assert [a for a in actions if a.startswith("run.")][-3:] == [
        "run.paused", "run.resumed", "run.stopped",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("state", "allowed"),
    [
        ("queued", {"pause", "stop", "resume"}),  # resume: nothing to do, already going
        ("running", {"pause", "stop", "resume"}),
        ("pausing", {"pause", "stop"}),
        ("paused", {"pause", "resume", "stop"}),
        ("stopping", {"stop"}),
        ("stopped", {"stop"}),
        ("completed", set()),
        ("failed", {"resume"}),
    ],
)
def test_invalid_state_changes_are_409(client, factory, state, allowed) -> None:
    for action in ("pause", "resume", "stop"):
        with session_scope(factory) as s:
            for run in s.execute(select(CrawlRun)).scalars():
                s.delete(run)
            s.flush()
            s.add(CrawlRun(run_id=f"r-{action}", status=state, phase="crawl"))
        answer = client.post(f"/api/runs/r-{action}/{action}")
        expected = 200 if action in allowed else 409
        assert answer.status_code == expected, (state, action, answer.text)
        if expected == 409:
            assert state in answer.json()["detail"]


def test_a_run_that_does_not_exist_is_404(client) -> None:
    for call in (client.get("/api/runs/none"), client.post("/api/runs/none/pause")):
        assert call.status_code == 404


def test_starting_twice_makes_one_run(client, factory) -> None:
    body = {"niches": ["seo"], "pages": 0}
    codes = [client.post("/api/runs", json=body).status_code for _ in range(2)]
    assert codes == [201, 409]
    assert client.get("/api/runs").json()["total"] == 1


def test_a_run_never_uses_more_searches_than_the_estimate(client, conn, handler, provider) -> None:
    body = {"niches": ["seo", "ai"], "pages": 2}
    estimate = client.post("/api/runs/estimate", json=body).json()
    assert (estimate["searches"], estimate["budget_left"], estimate["blocked"]) == (4, 10, None)
    assert provider.sent == []  # asking costs nothing
    run_id = client.post("/api/runs", json=body).json()["run_id"]
    work(conn)
    run = client.get(f"/api/runs/{run_id}").json()["run"]
    assert len(provider.sent) == 2 <= estimate["searches"]
    # both queries had only one page of results: the second pages were not paid for
    assert (run["status"], run["searches_used"]) == ("completed", 2)


@pytest.mark.parametrize("name", ["dataforseo", "serpapi"])
def test_the_dashboard_can_plan_a_run_without_the_search_login(
    make_client, config, name, respx_mock
) -> None:
    """In Docker only the workers hold it: the dashboard knows a word that stands for it, and
    must not offer that word to the provider as a login."""
    cfg = config.model_copy(update={"search": config.search.model_copy(update={"provider": name})})
    word = KEPT_ELSEWHERE
    client = make_client(cfg=cfg, dataforseo_login=word, dataforseo_password=word, serpapi_key=word)
    body = {"niches": ["seo"], "pages": 2}
    estimate = client.post("/api/runs/estimate", json=body).json()
    assert (estimate["searches"], estimate["account_left"], estimate["blocked"]) == (2, None, None)
    search = client.get("/api/overview").json()["search"]
    assert (search["configured"], search["left"]) == (True, None)
    assert client.post("/api/runs", json=body).status_code == 201
    assert not respx_mock.calls  # nobody was asked


def test_a_run_over_budget_is_refused(client, provider) -> None:
    body = {"niches": ["seo", "ai"], "pages": 6}  # 12 searches, 10 left
    assert "monthly budget" in client.post("/api/runs/estimate", json=body).json()["blocked"]
    answer = client.post("/api/runs", json=body)
    assert answer.status_code == 409 and "monthly budget" in answer.json()["detail"]
    assert provider.sent == [] and client.get("/api/runs").json()["total"] == 0


def test_the_daily_limit_can_be_set_and_taken_away(client, provider) -> None:
    def save(value) -> dict:
        body = {"changes": {"search": {"daily_budget": value}}, "name": None}
        answer = client.put("/api/settings", json=body)
        assert answer.status_code == 200, answer.text
        return answer.json()["config"]["search"]

    assert client.get("/api/settings").json()["config"]["search"]["daily_budget"] is None
    assert save(3)["daily_budget"] == 3
    body = {"niches": ["seo", "ai"], "pages": 2}  # 4 searches, 3 allowed today
    estimate = client.post("/api/runs/estimate", json=body).json()
    assert (estimate["searches"], estimate["budget_left"], estimate["blocked"]) == (3, 3, None)
    assert save(0)["daily_budget"] == 0
    blocked = client.post("/api/runs/estimate", json=body).json()["blocked"]
    assert "Today's limit of 0 searches" in blocked and "midnight UTC" in blocked
    assert client.post("/api/runs", json=body).status_code == 409 and provider.sent == []
    assert save(None)["daily_budget"] is None
    assert client.post("/api/runs/estimate", json=body).json()["searches"] == 4


def test_retry_only_takes_temporary_failures(client, factory, conn, handler) -> None:
    with session_scope(factory) as s:
        s.add(CrawlRun(run_id="old", status="completed"))
        s.flush()
        for domain, outcome, error in (
            ("failed.com", "failed", "homepage returned HTTP 503"),
            ("skipped.com", "skipped", None),
        ):
            site = Repos(s).websites.get(domain)
            s.add(
                RunItem(
                    run_id="old", website_id=site.id, state="done", outcome=outcome,
                    last_error=error,
                )
            )  # fmt: skip
        failed = Repos(s).websites.get("failed.com").id
        s.add(DeadLetter(website_id=failed, run_id="old", error="homepage returned HTTP 503"))
    detail = client.get("/api/runs/old").json()
    assert [(c["label"], c["temporary"]) for c in detail["failures"]] == [("Server error", True)]
    assert [(c["label"], c["temporary"]) for c in detail["skipped"]] == [
        ("robots.txt does not allow it", False)
    ]
    assert detail["retryable"] == 1
    assert client.post("/api/runs/old/retry").status_code == 200
    work(conn)
    assert handler.calls == ["failed.com"]
    assert client.post("/api/runs/old/retry").status_code == 409  # nothing left


def test_the_run_log(client, factory) -> None:
    with session_scope(factory) as s:
        s.add(CrawlRun(run_id="r", status="completed"))
        s.flush()
        for domain, stage, status, error in (
            ("good.com", "homepage", "ok", None),
            ("good.com", "article", "http_error", "HTTP 404"),
            ("mixed.com", "job", "error", "<script>alert(1)</script>"),
        ):
            site = Repos(s).websites.get(domain)
            Repos(s).crawl_log.add(
                run_id="r", stage=stage, status=status, website_id=site.id, error=error
            )
    lines = client.get("/api/runs/r/log").json()["lines"]
    assert [line["level"] for line in lines] == ["info", "warning", "error"]
    assert "<script>" in lines[2]["text"]  # unchanged: the page shows it as text
    get = lambda **p: client.get("/api/runs/r/log", params=p).json()["lines"]  # noqa: E731
    assert [x["site"] for x in get(site="good")] == ["good.com", "good.com"]
    assert [x["level"] for x in get(level="error")] == ["error"]
    assert get(after=lines[1]["id"]) == lines[2:]
    assert get(before=lines[1]["id"]) == lines[:1]


# --------------------------------------------------------------------------- sites


def test_filters(client) -> None:
    every = {"good.com", "mixed.com", "blank.com", "new1.com", "new2.com", "skipped.com",
             "failed.com"}  # fmt: skip
    assert ids(client) == every
    assert ids(client, q="new") == {"new1.com", "new2.com"}
    assert ids(client, q="100%") == set()  # % is not a wildcard here
    assert ids(client, label=["dofollow", "mixed"]) == {"good.com", "mixed.com"}
    assert ids(client, label="none", status="new") == {"new1.com", "new2.com"}
    assert ids(client, has="email") == {"good.com"}
    assert ids(client, min_confidence=0.6) == {"good.com"}
    assert ids(client, review=True) == {"mixed.com", "blank.com"}
    assert ids(client, niche="ai") == {"mixed.com", "new2.com"}
    assert client.get("/api/sites", params={"stage": "nonsense"}).status_code == 422
    assert client.get("/api/sites", params={"sort": "nonsense"}).status_code == 422


@pytest.mark.parametrize("sort", ["domain", "niche", "label", "confidence", "pricing",
                                  "last_crawled", "status"])  # fmt: skip
def test_every_column_can_be_sorted_both_ways(client, sort) -> None:
    for order in ("asc", "desc"):
        page = client.get("/api/sites", params={"sort": sort, "order": order}).json()
        assert page["total"] == len(page["rows"]) == 7


def test_the_strip_the_filters_and_the_cli_agree(client, factory) -> None:
    overview = client.get("/api/overview").json()
    for stage, count in overview["pipeline"].items():
        assert client.get("/api/sites", params={"stage": stage}).json()["total"] == count, stage
    assert overview["pipeline"]["discovered"] == 7
    with session_scope(factory) as s:
        stats = collect_stats(s)
    assert overview["pipeline"]["stored"] == stats.sites_by_status["crawled"]
    assert overview["pipeline"]["failed"] == stats.sites_by_status["failed"]
    assert overview["review"] == stats.review_queue == 2
    shown = {r["niche"]: r["dofollow"] for r in overview["results"]}
    assert shown == {n: v.get("dofollow", 0) for n, v in stats.labels_by_niche.items()}


def exported(answer) -> set[str]:
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/csv")
    rows = csv.DictReader(io.StringIO(answer.content.decode("utf-8-sig")))
    return {row["domain"] for row in rows}


def test_export_is_exactly_the_filter_or_the_selection(client) -> None:
    rows = client.get("/api/sites").json()["rows"]
    chosen = [r["id"] for r in rows if r["domain"] in ("good.com", "new1.com")]
    assert exported(client.post("/api/sites/export", json={"ids": chosen})) == {
        "good.com", "new1.com",
    }  # fmt: skip
    flt = {"label": ["dofollow", "mixed"]}
    assert exported(client.post("/api/sites/export", json={"filter": flt})) == ids(client, **flt)
    assert exported(client.post("/api/sites/export", json={"filter": {}})) == ids(client)
    rest = {"filter": {}, "without": chosen}  # everything ticked, then two rows unticked
    assert exported(client.post("/api/sites/export", json=rest)) == ids(client) - {
        "good.com", "new1.com",
    }  # fmt: skip
    assert client.post("/api/sites/export", json={}).status_code == 422


def test_bulk_exclude_niche_and_recrawl(client, conn, handler) -> None:
    by_name = {r["domain"]: r["id"] for r in client.get("/api/sites").json()["rows"]}
    bulk = lambda action, names, **more: client.post(  # noqa: E731
        "/api/sites/bulk",
        json={"action": action, "selection": {"ids": [by_name[n] for n in names]}, **more},
    )
    assert bulk("exclude", ["mixed.com"]).json()["changed"] == 1
    assert "mixed.com" not in ids(client) and ids(client, excluded=True) == {"mixed.com"}
    assert client.get("/api/overview").json()["pipeline"]["discovered"] == 6
    assert bulk("recrawl", ["mixed.com"]).status_code == 409  # excluded
    bulk("include", ["mixed.com"])
    assert bulk("set_niche", ["good.com"], niche="ai").status_code == 200
    assert "good.com" in ids(client, niche="ai")
    answer = bulk("recrawl", ["good.com"])
    assert answer.json()["changed"] == 1 and answer.json()["run_id"]
    work(conn)
    assert handler.calls == ["good.com"]
    assert bulk("exclude", []).status_code == 422


def test_site_detail_and_label_by_hand(client) -> None:
    client.put("/api/settings", json={"name": "Dev"})
    row = client.get("/api/sites", params={"q": "mixed"}).json()["rows"][0]
    path = f"/api/sites/{row['id']}"
    before = client.get(path).json()
    assert before["policy"]["reason"] and before["policy"]["why_doubtful"]
    body = {"label": "dofollow", "note": "checked"}
    after = client.post(f"{path}/label", json=body).json()
    policy = after["policy"]
    assert (policy["label"], policy["manual_label"], policy["auto_label"]) == (
        "dofollow", "dofollow", "mixed",
    )  # fmt: skip
    assert policy["manual_by"] == "Dev" and policy["note"] == "checked"
    assert policy["needs_review"] is False and after["can_undo"] is True
    client.post(f"{path}/label", json=body)  # clicked twice
    changes = client.get(path).json()["changes"]
    assert [(c["action"], c["actor"], c["note"]) for c in changes] == [
        ("label.set", "Dev", "checked")
    ]
    undone = client.post(f"{path}/label/undo").json()
    assert undone["policy"]["label"] == "mixed" and undone["policy"]["manual_label"] is None
    assert client.post(f"{path}/label", json={"label": "nonsense"}).status_code == 422
    assert client.get("/api/sites/99999").status_code == 404


def test_the_review_queue_shrinks(client) -> None:
    queue = client.get("/api/review").json()
    assert queue["total"] == 2
    first, second = (x["site"] for x in queue["sites"])
    skipped = client.get("/api/review", params={"skip": [first["id"]]}).json()
    assert [x["site"]["id"] for x in skipped["sites"]] == [second["id"]] and skipped["total"] == 2
    client.post(f"/api/sites/{first['id']}/label", json={"label": "nofollow"})
    queue = client.get("/api/review").json()
    assert queue["total"] == 1 and queue["sites"][0]["site"]["id"] != first["id"]


# ------------------------------------------------------------------------ settings


def test_settings_are_saved_checked_and_shared(client, conn, factory) -> None:
    saved = client.put("/api/settings", json={"changes": {"crawl": {"max_retries": 2}}}).json()
    assert saved["config"]["crawl"]["max_retries"] == 2
    assert saved["defaults"]["crawl"]["max_retries"] == 1
    assert saved["changed"] == ["crawl.max_retries"]
    for changes in (
        {"crawl": {"min_delay": 0}},
        {"crawl": {"respect_robots": False}},
        {"queue": {"lock_ttl": 1}},
        {"niches": []},
        {"schedule": {"run_at": "99:99"}},
    ):
        answer = client.put("/api/settings", json={"changes": changes})
        assert answer.status_code == 422, changes
    assert client.get("/api/settings").json()["changed"] == ["crawl.max_retries"]


def upload(client, content, path="/api/settings/seeds", kind="text/csv"):
    return client.post(path, content=content, headers={"content-type": kind})


def test_seed_upload(client) -> None:
    text = "domain,niche\nfresh.com,seo\ngood.com,seo\nfresh.com,seo\nnot a site,seo\n"
    preview = upload(client, text, "/api/settings/seeds/preview").json()
    counts = {k: preview[k] for k in ("total", "new", "known", "invalid", "duplicates")}
    assert counts == {"total": 4, "new": 1, "known": 1, "invalid": 1, "duplicates": 1}
    assert "fresh.com" not in ids(client)  # a preview changes nothing
    assert upload(client, text).json()["new"] == 1
    assert "fresh.com" in ids(client, status="new", niche="seo")


CRAWL = "/api/settings/seeds?crawl=true"


def test_an_uploaded_file_is_crawled_at_once(client, conn, handler) -> None:
    text = "domain,niche\nfresh.com,seo\ngood.com,seo\nother.com,\n"
    answer = upload(client, text, CRAWL).json()
    assert (answer["new"], answer["known"], answer["crawling"]) == (2, 1, 2)
    work(conn)
    # not the sites that were waiting already, and not the one that is known
    assert handler.calls == ["fresh.com", "other.com"]
    run = client.get(f"/api/runs/{answer['run_id']}").json()["run"]
    assert (run["source"], run["searches_used"], run["status"]) == ("import", 0, "completed")
    # the same file again: nothing is new, so nothing starts
    again = upload(client, text, CRAWL).json()
    assert (again["new"], again["run_id"], again["crawling"]) == (0, None, 0)
    assert client.get("/api/runs").json()["total"] == 1


def test_an_uploaded_file_joins_the_active_run(client, conn, handler) -> None:
    first = upload(client, "domain\nfresh.com\n", CRAWL).json()
    second = upload(client, "domain\nother.com\n", CRAWL).json()
    assert first["run_id"] == second["run_id"]
    work(conn)
    assert handler.calls == ["fresh.com", "other.com"]


def test_a_long_uploaded_file_is_crawled_completely(client, conn, handler) -> None:
    names = [f"site-{n:03}.com" for n in range(control.AT_ONCE + 5)]
    answer = upload(client, "domain\n" + "\n".join(names), CRAWL).json()
    assert answer["crawling"] == len(names)
    work(conn)
    assert sorted(handler.calls) == names


def test_an_upload_saves_nothing_when_it_cannot_be_crawled(make_client, conn, monkeypatch) -> None:
    text = "domain\nfresh.com\n"
    demo = make_client(demo=True)
    assert upload(demo, text, CRAWL).status_code == 409

    def away():
        raise RedisConnectionError("away")

    monkeypatch.setattr(conn, "ping", away)
    client = make_client()
    assert upload(client, text, CRAWL).status_code == 503
    assert "fresh.com" not in ids(client)
    assert upload(client, text).status_code == 200  # only saving needs no queue


@pytest.mark.parametrize(
    ("content", "kind"),
    [
        (b"name,city\nx,y\n", "text/csv"),
        (b"", "text/csv"),
        (b"domain\n\x00\x01", "text/csv"),
        (b"domain\n\xff\xfe", "text/csv"),
        (b"domain\na.com\n", "application/zip"),
        (b"domain\n" + b"a.com\n" * 200_000, "text/csv"),
    ],
)
def test_bad_uploads_are_refused(client, content, kind) -> None:
    assert upload(client, content, kind=kind).status_code in (413, 422)


def test_saved_views(client) -> None:
    view = {"name": "Dofollow, free, has email", "query": "label=dofollow&pricing=free&has=email"}
    made = client.post("/api/views", json=view)
    assert made.status_code == 201
    assert client.post("/api/views", json=view).status_code == 409
    assert [v["name"] for v in client.get("/api/views").json()] == [view["name"]]
    assert client.delete(f"/api/views/{made.json()['id']}").status_code == 204
    assert client.get("/api/views").json() == []


# --------------------------------------------------------------- live updates, pages


def test_live_updates_send_the_state_and_then_changes(client) -> None:
    live = client.app.state.live

    async def watch() -> list[str]:
        stream = live.listen()
        got = [await anext(stream), await anext(stream)]
        await asyncio.to_thread(live._publish, live.snapshot())
        got.append(await asyncio.wait_for(anext(stream), 5))
        await asyncio.to_thread(live._publish, live.snapshot())  # the same again: silence
        assert next(iter(live._listeners))[1].empty()
        await stream.aclose()
        return got

    retry, first, second = asyncio.run(watch())
    assert retry.startswith("retry:")
    for message in (first, second):
        event, data = message.strip().split("\n")
        assert event == "event: overview" and json.loads(data[6:])["pipeline"]["discovered"] == 7
    assert not live._listeners  # a closed window is forgotten


def test_the_frontend_is_served_for_every_screen(make_client, tmp_path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("1")
    (tmp_path / "index.html").write_text("<title>Waypost</title>")
    (tmp_path / "theme.js").write_text("theme")
    client = make_client(web=tmp_path)
    for path in ("/", "/sites", "/runs/abc", "/../../secret"):
        answer = client.get(path)
        assert answer.status_code == 200 and "Waypost" in answer.text
    assert client.get("/assets/app.js").text == "1"
    assert client.get("/theme.js").text == "theme"
    assert "javascript" in client.get("/theme.js").headers["content-type"]
    assert client.get("/api/nothing").status_code == 404


def test_the_committed_api_description_is_current() -> None:
    committed = Path(__file__).parents[2] / "web" / "openapi.json"
    assert json.loads(committed.read_text(encoding="utf-8")) == schema(), (
        "run: python -m prospector.dashboard.openapi web/openapi.json && npm --prefix web run types"
    )


# ---------------------------------------------------------------------------- demo


def test_the_demo_cannot_start_runs(make_client) -> None:
    client = make_client(demo=True)
    assert client.get("/api/session").json()["demo"] is True
    body = {"niches": ["seo"], "pages": 0}
    assert client.post("/api/runs", json=body).status_code == 409
    one = {"action": "recrawl", "selection": {"ids": [1]}}
    assert client.post("/api/sites/bulk", json=one).status_code == 409
    assert client.get("/api/runs").json()["total"] == 0


def test_demo_data_lives_in_its_own_database(tmp_path) -> None:
    from prospector.demo import demo_url, seed_demo
    from prospector.storage import migrate
    from prospector.storage.db import make_engine

    url = f"sqlite:///{(tmp_path / 'real.db').as_posix()}"
    migrate.upgrade(url)
    assert demo_url(url) != url and demo_url("postgresql://u:p@h/db").endswith("/db_demo")
    assert seed_demo(url, 60) == 60
    assert seed_demo(url, 50) == 50  # again: starts over
    for target, expected in ((url, 0), (demo_url(url), 50)):
        engine = make_engine(target)
        with session_scope(make_session_factory(engine)) as s:
            domains = list(s.execute(select(Website.domain)).scalars())
        engine.dispose()
        assert len(domains) == expected and all(d.endswith(".example") for d in domains)


# ----------------------------------------------------------------- SEC-08, SEC-12


PASSWORD = "a-test-password"


def test_guessing_is_slowed_down_and_blocks_nobody_else(make_client, monkeypatch) -> None:
    from prospector.dashboard import app as dashboard

    clock = [1000.0]
    monkeypatch.setattr(
        dashboard, "LoginLimit", lambda: security.LoginLimit(clock=lambda: clock[0])
    )
    client = make_client(dashboard_password=PASSWORD)

    def attempt(password: str) -> int:
        return client.post("/api/login", json={"password": password}).status_code

    started = time.monotonic()
    assert [attempt(f"guess-{n}") for n in range(6)] == [401] * 5 + [429]
    assert time.monotonic() - started < 2  # nobody waits inside the server
    assert attempt(PASSWORD) == 429  # not even the right one, or guessing would go on
    clock[0] += 1.1
    assert attempt("guess") == 401
    refused = client.post("/api/login", json={"password": "x"})
    assert refused.headers["retry-after"] == "2" and "wait 2 seconds" in refused.json()["detail"]
    for _ in range(20):  # the wait doubles, but the owner can always come back after a minute
        clock[0] += 61
        assert attempt("guess") == 401
    clock[0] += 61
    assert attempt(PASSWORD) == 200
    assert attempt("typo") == 401 and attempt(PASSWORD) == 200  # counting starts again


def test_signing_out_ends_the_session_everywhere(make_client) -> None:
    client = make_client(dashboard_password=PASSWORD)
    client.post("/api/login", json={"password": PASSWORD})
    stolen = client.cookies["waypost_session"]
    other = make_client(dashboard_password=PASSWORD)
    assert client.get("/api/overview").status_code == 200
    client.post("/api/logout")
    client.cookies.set("waypost_session", stolen)
    assert client.get("/api/overview").status_code == 401
    assert other.get("/api/overview").status_code == 401


def test_sessions_end_and_cannot_pile_up() -> None:
    clock = [1000.0]
    sessions = security.Sessions("pw", clock=lambda: clock[0])
    first = sessions.login("pw")
    later = [sessions.login("pw") for _ in range(security.MAX_SESSIONS)]
    assert not sessions.valid(first) and all(sessions.valid(c) for c in later)
    clock[0] += security.SESSION_SECONDS + 1
    assert not any(sessions.valid(c) for c in later)
    for nonsense in (None, "", "x", "9999999999.abc"):
        assert not sessions.valid(nonsense)
        sessions.logout(nonsense)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_the_cookie_is_for_https_only_where_https_is_used(make_client, scheme) -> None:
    client = make_client(dashboard_password=PASSWORD)
    headers = {"origin": f"{scheme}://localhost:8700"}
    cookie = client.post("/api/login", json={"password": PASSWORD}, headers=headers)
    assert cookie.status_code == 200
    assert ("secure" in cookie.headers["set-cookie"].lower()) == (scheme == "https")


# --------------------------------------------------------------------- marketplace


@pytest.fixture
def market(client, factory):
    with session_scope(factory) as s:
        repos = Repos(s)
        by_name = {w.domain: w.id for w in s.execute(select(Website)).scalars()}
        for name, category, pricing in (
            ("good.com", "Marketing & SEO", "paid"),
            ("mixed.com", None, "not_stated"),
            ("skipped.com", "Travel", "free"),  # was a guest post site once
        ):
            repos.websites.set_info(by_name[name], category=category, language="en")
            repos.guest_post_pages.upsert(
                by_name[name], f"https://{name}/write", pricing=pricing,
                pricing_source_text="A post costs $50." if pricing == "paid" else None,
                accepted_topics=["SEO"], word_count_rule="min 800 words",
            )  # fmt: skip
        for n, sign in ((1, "byline"), (2, None)):
            s.add(
                SampleArticle(
                    website_id=by_name["good.com"], url=f"https://good.com/{n}", guest_sign=sign,
                    title=f"Article {n}", published_at=datetime(2026, n, 1, tzinfo=UTC),
                    outbound_links=0, dofollow_links=0, nofollow_links=0, dofollow_domains=0,
                    nofollow_domains=0,
                )
            )  # fmt: skip
    return by_name


def cards(client, **params) -> list[str]:
    answer = client.get("/api/market", params=params)
    assert answer.status_code == 200, answer.text
    assert answer.json()["total"] >= len(answer.json()["rows"])
    return [r["domain"] for r in answer.json()["rows"]]


def test_the_marketplace_has_crawled_sites_with_a_guest_page(client, market) -> None:
    assert cards(client) == ["good.com", "mixed.com"]  # not blank.com, and not skipped.com
    card = client.get("/api/market").json()["rows"][0]
    assert (card["category"], card["pricing"], card["pricing_text"]) == (
        "Marketing & SEO", "paid", "A post costs $50.",
    )  # fmt: skip
    assert (card["emails"], card["word_count"], card["topics"]) == (1, "min 800 words", ["SEO"])
    assert card["guide_url"] == "https://good.com/write"
    assert card["sample_url"] == "https://good.com/1"  # the newer one has no guest author
    facets = client.get("/api/market/facets").json()
    assert facets["category"] == {"Marketing & SEO": 1, "none": 1}
    assert facets["pricing"] == {"paid": 1, "not_stated": 1}


def test_marketplace_filters_sorting_and_pages(client, market) -> None:
    assert cards(client, category="Marketing & SEO") == ["good.com"]
    assert cards(client, category=["none", "Marketing & SEO"]) == ["good.com", "mixed.com"]
    assert cards(client, category="Travel") == []  # that site is not on offer
    assert cards(client, language="en", pricing="paid", has="email") == ["good.com"]
    assert cards(client, q="mix") == ["mixed.com"]
    assert cards(client, sort="domain", order="desc") == ["mixed.com", "good.com"]
    assert cards(client, limit=1, offset=1) == ["mixed.com"]
    assert client.get("/api/market", params={"sort": "price; drop"}).status_code == 422
    assert client.get("/api/market", params={"limit": 101}).status_code == 422


def test_numbers_on_the_card_as_filters_in_order_and_in_the_export(client, factory, market) -> None:
    assert client.get("/api/market").json()["rows"][0]["numbers"] is None
    with session_scope(factory) as s:
        s.add(
            SiteNumbers(
                website_id=market["mixed.com"], traffic=0, keywords=3, link_rank=20, spam_score=40,
                backlinks=None, linking_sites=7, checked_at=datetime(2026, 12, 1, tzinfo=UTC),
                registered_on=date(2010, 5, 6),
            )
        )  # fmt: skip
    rows = {r["domain"]: r for r in client.get("/api/market").json()["rows"]}
    numbers = rows["mixed.com"]["numbers"]
    assert (numbers["traffic"], numbers["backlinks"], numbers["registered_on"]) == (
        0, None, "2010-05-06",
    )  # fmt: skip
    # a site without the number never passes a filter on it
    assert cards(client, min_traffic=0) == ["mixed.com"]
    assert cards(client, min_traffic=1) == []
    assert cards(client, min_rank=20, max_spam=40) == ["mixed.com"]
    assert cards(client, max_spam=39) == []
    # ... and comes last in either order
    for order in ("asc", "desc"):
        assert cards(client, sort="traffic", order=order) == ["mixed.com", "good.com"]
    assert client.get("/api/market", params={"min_rank": 101}).status_code == 422

    answer = client.post("/api/sites/export", json={"filter": {"min_traffic": 0}})
    (row,) = csv.DictReader(io.StringIO(answer.text.lstrip("\ufeff")))
    assert (row["monthly_traffic"], row["backlinks"], row["domain_registered"]) == (
        "0", "", "2010-05-06",
    )  # fmt: skip


def test_shortlist_block_and_category_by_hand(client, factory, market) -> None:
    def bulk(action, name, **more):
        body = {"action": action, "selection": {"ids": [market[name]]}, **more}
        return client.post("/api/sites/bulk", json=body)

    assert bulk("shortlist", "mixed.com").json()["changed"] == 1
    assert cards(client, shortlisted="true") == ["mixed.com"]
    flt = {"shortlisted": True, "has": ["guidelines"], "stage": "stored"}
    assert exported(client.post("/api/sites/export", json={"filter": flt})) == {"mixed.com"}
    assert bulk("unshortlist", "mixed.com").status_code == 200
    assert cards(client, shortlisted="true") == []

    assert bulk("exclude", "good.com").status_code == 200
    assert cards(client) == ["mixed.com"] and cards(client, excluded="true") == ["good.com"]
    assert bulk("include", "good.com").status_code == 200

    assert bulk("set_category", "mixed.com", category="No such thing").status_code == 422
    assert bulk("set_category", "mixed.com", category="Travel").status_code == 200
    assert cards(client, category="Travel") == ["mixed.com"]
    assert "Travel" in client.get("/api/market/categories").json()
    with session_scope(factory) as s:
        Repos(s).websites.set_found_category(market["mixed.com"], "Law")  # the next crawl
    assert cards(client, category="Travel") == ["mixed.com"]
    with session_scope(factory) as s:
        actions = [a.action for a in s.execute(select(AuditLog)).scalars()]
    assert {"site.shortlist", "site.unshortlist", "site.set_category"} <= set(actions)
