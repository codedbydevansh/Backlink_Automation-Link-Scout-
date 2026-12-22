"""DataForSEO provider: request, answers, error codes, cost (respx and a local server)."""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
import respx

from prospector.config import AppConfig, AppContext, ConfigError, SearchConfig, load_settings
from prospector.discovery.providers import (
    AuthError,
    DataForSeoProvider,
    QuotaExceededError,
    RateLimitedError,
    SearchProviderError,
    dataforseo,
    make_provider,
)
from prospector.discovery.providers.dataforseo import API_BASE, estimate_cost, parse_response
from prospector.discovery.service import DiscoveryService
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import SearchQuery, Website

URL = f"{API_BASE}/serp/google/organic/live/regular"
ACCOUNT = f"{API_BASE}/appendix/user_data"
LOGIN, PASSWORD = "me@corp.com", "api-password-123"


def answer(pages: int = 1, per_page: int = 9, cost: float = 0.004, prefix: str = "site") -> dict:
    """The documented response shape: ads and other elements are mixed in with the results."""
    items: list[dict] = [{"type": "paid", "page": 1, "url": "https://ad.com/", "title": "Ad"}]
    for page in range(1, pages + 1):
        items += [
            {
                "type": "organic",
                "rank_group": (page - 1) * per_page + i + 1,
                "page": page,
                "url": f"https://{prefix}{page}-{i}.com/write-for-us",
                "title": "Write for us",
                "description": "We accept guest posts",
            }
            for i in range(per_page)
        ]
    items.append({"type": "people_also_ask", "page": 1, "title": "?", "url": None})
    result = {"keyword": "x", "pages_count": pages, "items_count": len(items), "items": items}
    task = {"status_code": 20000, "status_message": "Ok.", "cost": cost, "result": [result]}
    return {"status_code": 20000, "status_message": "Ok.", "cost": cost, "tasks": [task]}


def failure(code: int, message: str = "nope", *, top: bool = False) -> dict:
    task = {"status_code": code, "status_message": message, "cost": 0, "result": None}
    head = (code, message) if top else (20000, "Ok.")
    body = {"status_code": head[0], "status_message": head[1], "cost": 0}
    return {**body, "tasks": None if top else [task]}


async def no_sleep(seconds: float) -> None:
    return None


def provider(**kw) -> DataForSeoProvider:
    return DataForSeoProvider(LOGIN, PASSWORD, sleep=no_sleep, **kw)


# -------------------------------------------------------------------- request


@respx.mock
async def test_request_and_results() -> None:
    route = respx.post(URL).respond(json=answer(pages=3))
    page = await provider(pages=3).search('"write for us" c++ 100% remote')
    request = route.calls.last.request
    assert json.loads(request.content) == [
        {
            "keyword": '"write for us" c%2B%2B 100%25 remote',  # the API decodes + and %
            "location_code": 2840,
            "language_code": "en",
            "depth": 30,
            "resolve_poisoned_results": True,
            "resolve_goto_urls": True,
        }
    ]
    token = base64.b64encode(f"{LOGIN}:{PASSWORD}".encode()).decode()
    assert request.headers["authorization"] == f"Basic {token}"
    assert len(page.results) == 27  # no ads, no "people also ask"
    assert page.results[0].url == "https://site1-0.com/write-for-us"
    assert (page.page_counts, page.has_more, page.cost_usd) == ((9, 9, 9), True, 0.004)
    assert PASSWORD not in json.dumps(page.raw)
    assert parse_response(page.raw, 3).results == page.results  # a saved copy can be replayed


@respx.mock
async def test_fewer_pages_than_asked_means_no_more() -> None:
    respx.post(URL).respond(json=answer(pages=1))
    page = await provider(pages=3).search("q")
    assert page.page_counts == (9,) and page.has_more is False


def test_wrapped_google_links_are_not_sites() -> None:
    """A real reply (2026-12-22, without resolve_goto_urls): every link hides its site."""
    path = Path(__file__).resolve().parents[1] / "fixtures" / "dataforseo" / "goto_links.json"
    page = parse_response(json.loads(path.read_text(encoding="utf-8")))
    assert page.results == [] and page.page_counts == (10,)
    assert page.cost_usd == 0.004  # paid all the same


# --------------------------------------------------------------------- errors


@respx.mock
async def test_no_results_is_not_an_error() -> None:
    respx.post(URL).respond(json=failure(40102, "No Search Results."))
    page = await provider().search("q")
    assert page.results == [] and not page.has_more


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (401, failure(40100, "You are not authorized", top=True), AuthError),
        (200, failure(40104, "please verify your account"), AuthError),
        (200, failure(40207, "ip not whitelisted"), AuthError),
        (402, failure(40200, "payment required", top=True), QuotaExceededError),
        (200, failure(40210, "insufficient funds"), QuotaExceededError),
        (200, failure(40203, "cost limit"), QuotaExceededError),
        (200, failure(40501, "Invalid Field"), SearchProviderError),
        (404, {}, SearchProviderError),
    ],
)
@respx.mock
async def test_errors_that_are_not_retried(status, body, error) -> None:
    route = respx.post(URL).respond(status, json=body)
    with pytest.raises(error) as info:
        await provider().search("q")
    assert type(info.value) is error and route.call_count == 1
    assert PASSWORD not in str(info.value) and LOGIN not in str(info.value)


@respx.mock
async def test_temporary_errors_are_retried() -> None:
    responses = [
        httpx.Response(200, json=failure(40209, "too many simultaneous queries")),
        httpx.Response(500, json=failure(50000, "internal error", top=True)),
        httpx.Response(200, json=failure(40103, "task execution failed")),
        httpx.Response(200, json=answer()),
    ]
    route = respx.post(URL).mock(side_effect=responses)
    assert len((await provider().search("q")).results) == 9
    assert route.call_count == 4

    respx.post(URL).mock(return_value=httpx.Response(200, json=failure(40202)))
    with pytest.raises(RateLimitedError):
        await provider(max_retries=1).search("q")


@respx.mock
async def test_unanswered_request_is_not_sent_again() -> None:
    """It may have been charged already."""
    route = respx.post(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(SearchProviderError, match="no answer"):
        await provider().search("q")
    assert route.call_count == 1


# ----------------------------------------------------------------------- money


@respx.mock
async def test_balance_becomes_a_number_of_searches(caplog) -> None:
    def account(balance: float) -> dict:
        result = {"login": LOGIN, "money": {"total": 5, "balance": balance}}
        return {"status_code": 20000, "tasks": [{"status_code": 20000, "result": [result]}]}

    with caplog.at_level("DEBUG"):
        for balance, searches in ((1.0, 250), (0.012, 3), (0.0119, 2), (0, 0), (-5.5, 0)):
            respx.get(ACCOUNT).respond(json=account(balance))
            assert await provider().remaining_searches() == searches
    assert LOGIN not in caplog.text and PASSWORD not in caplog.text


def test_cost_estimate() -> None:
    assert estimate_cost('"write for us" seo', 1) == pytest.approx(0.004)
    assert estimate_cost('"write for us" seo', 3) == pytest.approx(0.008)
    assert estimate_cost('intitle:"write for us" seo', 1) == pytest.approx(0.02)  # 5 times
    assert estimate_cost("inurl:write-for-us site:a.com", 1) == pytest.approx(0.1)  # 5 x 5


# ------------------------------------------------------------------- discovery


def config(**search) -> AppConfig:
    search = {"provider": "dataforseo", "max_pages": 3, **search}
    return AppConfig(niches=["seo", "ai"], footprints=["write for us"], search=search)


def test_operator_queries_are_off_unless_asked_for() -> None:
    assert SearchConfig(provider="dataforseo").query_variants == ("phrase",)
    assert SearchConfig(provider="serpapi").query_variants == ("phrase", "intitle", "inurl")
    chosen = SearchConfig(provider="dataforseo", variants=["phrase", "intitle"])
    assert chosen.query_variants == ("phrase", "intitle")


@respx.mock
async def test_every_page_counts_against_the_budget(engine) -> None:
    factory = make_session_factory(engine)
    respx.get(ACCOUNT).respond(json={"tasks": [{"result": [{"money": {"balance": 1}}]}]})
    bodies = [answer(pages=3, cost=0.008, prefix=p) for p in ("a", "b")]
    route = respx.post(URL).mock(side_effect=[httpx.Response(200, json=b) for b in bodies])
    svc = DiscoveryService(config(monthly_budget=5), factory, provider(pages=3))

    plan = await svc.plan()
    assert (plan.queries, plan.planned, plan.limit) == (2, 6, 5)
    assert plan.cost_usd == pytest.approx(0.016)
    assert "estimated cost:      up to $0.016" in plan.lines()

    report = await svc.run(plan=plan)
    # the second query needs 3 pages, and only 2 are left
    assert route.call_count == 1 and report.budget_exhausted
    assert (report.requests_sent, report.new_sites) == (3, 27)
    assert report.cost_usd == pytest.approx(0.008)
    with session_scope(factory) as s:
        rows = s.query(SearchQuery).order_by(SearchQuery.page).all()
        assert [(r.page, r.results_count) for r in rows] == [(1, 9), (2, 9), (3, 9)]
        assert s.query(Website).count() == 27

    # with a bigger budget the first query is not paid for again
    again = DiscoveryService(config(monthly_budget=50), factory, provider(pages=3))
    report = await again.run()
    assert route.call_count == 2 and report.requests_sent == 3 and report.requests_cached == 1


def test_missing_login_is_clear() -> None:
    settings = load_settings(database_url="sqlite://", dataforseo_login="me@corp.com")
    with pytest.raises(ConfigError, match="DATAFORSEO_PASSWORD not set"):
        make_provider(AppContext(settings=settings, config=config()))


# ------------------------------------------------- the real client over real HTTP


@pytest.fixture
def api(monkeypatch):
    """A local stand-in for api.dataforseo.com."""
    seen: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # keep-alive, like the real server

        def _json(self, body: dict) -> None:
            seen.append((self.command, self.path))
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            self._json(answer(per_page=6))

        def do_GET(self) -> None:
            self._json({"tasks": [{"result": [{"money": {"balance": 1 - 0.004 * len(seen)}}]}]})

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/v3"
    real = dataforseo.DataForSeoProvider
    monkeypatch.setattr(
        "prospector.discovery.providers.DataForSeoProvider",
        lambda *a, **kw: real(*a, **kw, base_url=base),
    )
    yield seen
    server.shutdown()
    server.server_close()


def test_smoke_test_with_dataforseo(api, tmp_path, monkeypatch, conn) -> None:
    """Search, then crawl, then the balance again: two event loops, one search."""
    from prospector import smoke
    from prospector.queue.jobs import WorkerContext, set_worker_context
    from prospector.queue.workers import make_worker
    from prospector.storage import migrate
    from prospector.storage.db import make_engine

    monkeypatch.setenv("PROSPECTOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(smoke.Worker, "count", lambda connection: 1)
    url = f"sqlite:///{(tmp_path / 's.db').as_posix()}"
    migrate.upgrade(url)
    factory = make_session_factory(make_engine(url))
    settings = load_settings(
        database_url=url,
        user_agent_contact_email="ops@corp.com",
        dataforseo_login=LOGIN,
        dataforseo_password=PASSWORD,
    )
    ctx = AppContext(settings=settings, config=config())
    set_worker_context(WorkerContext(ctx.config, factory, conn, lambda *a: "ok"))
    real_wait = smoke.wait_for_run

    def wait(*args, **kwargs):
        make_worker(conn, simple=True).work(burst=True, logging_level="ERROR")
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(smoke, "wait_for_run", wait)
    lines: list[str] = []
    try:
        first = smoke.run_smoke_test(ctx, factory, conn, lines.append)
        assert [m for m, _ in api] == ["GET", "POST", "GET"]
        assert (first.searches_this_run, first.cost_usd) == (1, 0.004)
        assert first.left_after is not None and first.left_after < first.left_before
        assert len(first.sites) == 5
        second = smoke.run_smoke_test(ctx, factory, conn, lines.append)
        assert len(api) == 3 and second.searches_this_run == 0  # nothing was sent
    finally:
        set_worker_context(None)
    saved = (tmp_path / "data" / "smoke-test" / "search-dataforseo.json").read_text("utf-8")
    assert PASSWORD not in saved + "".join(lines) and LOGIN not in saved + "".join(lines)
