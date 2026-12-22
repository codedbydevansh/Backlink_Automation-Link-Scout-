"""Fetcher: robots before every request, redirects, retries, caps, logging, GET only."""

from __future__ import annotations

import httpx
import pytest
import respx

from prospector.crawler.fetcher import (
    Fetcher,
    FetchError,
    PageBudgetExceededError,
    RobotsDisallowedError,
)
from prospector.crawler.robots import RobotsUnavailableError
from tests.site_mock import BASE, FakeClock, html, mount, read, text

UA = "ProspectorBot/1.0 (+contact: ops@example.com)"


class LogSink:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    def __call__(self, stage, url, status, http_status, error, duration_ms) -> None:
        self.rows.append((stage, url, status, http_status, error))

    def statuses(self) -> list[str]:
        return [r[2] for r in self.rows]


class FakeRenderer:
    def __init__(
        self, html: str | None = "<html><body><p>" + "rendered " * 60 + "</p></body></html>"
    ) -> None:
        self.html = html
        self.calls: list[str] = []

    async def render(self, url: str) -> str | None:
        self.calls.append(url)
        return self.html


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def sink() -> LogSink:
    return LogSink()


@pytest.fixture
async def make_fetcher(clock, sink):
    clients = []

    def _make(**kw) -> Fetcher:
        client = httpx.AsyncClient()
        clients.append(client)
        return Fetcher(
            client,
            user_agent=UA,
            limiter=clock.limiter(),
            log=sink,
            sleep=clock.sleep,
            **{"max_retries": 2, **kw},
        )

    yield _make
    for c in clients:
        await c.aclose()


@respx.mock
async def test_fetch_checks_robots_first_and_sends_ua(make_fetcher, clock, sink) -> None:
    mount(respx.mock, clock=clock)
    f = make_fetcher()
    page = await f.fetch(f"{BASE}/write-for-us/", "guidelines")
    assert page.ok and page.is_html and "Write for Us" in page.text
    urls = [str(c.request.url) for c in respx.calls]
    assert urls == [f"{BASE}/robots.txt", f"{BASE}/write-for-us/"]
    assert all(c.request.method == "GET" for c in respx.calls)
    assert all(c.request.headers["user-agent"] == UA for c in respx.calls)
    assert [r[0] for r in sink.rows] == ["robots", "guidelines"]


@respx.mock
async def test_disallowed_page_is_never_requested(make_fetcher, clock, sink) -> None:
    mount(respx.mock, clock=clock)
    f = make_fetcher()
    with pytest.raises(RobotsDisallowedError):
        await f.fetch(f"{BASE}/private/members-area/", "page")
    assert [str(c.request.url) for c in respx.calls] == [f"{BASE}/robots.txt"]
    assert sink.rows[-1][2] == "robots_disallowed"
    assert f.pages_fetched == 0


@respx.mock
async def test_unreachable_robots_blocks_everything(make_fetcher, clock) -> None:
    mount(respx.mock, {"/robots.txt": text("down", 503)}, clock=clock)
    with pytest.raises(RobotsUnavailableError):
        await make_fetcher().fetch(f"{BASE}/", "homepage")


@respx.mock
async def test_same_site_redirect_followed_and_rechecked(make_fetcher, clock) -> None:
    mount(
        respx.mock,
        {
            "/old-guidelines/": html("", 301, location="/write-for-us/"),
            "/to-private/": html("", 302, location="/private/x/"),
        },
        clock=clock,
    )
    f = make_fetcher()
    page = await f.fetch(f"{BASE}/old-guidelines/", "guidelines")
    assert page.final_url == f"{BASE}/write-for-us/" and page.url == f"{BASE}/old-guidelines/"
    assert f.pages_fetched == 2
    with pytest.raises(RobotsDisallowedError):  # redirect hop into a disallowed path
        await f.fetch(f"{BASE}/to-private/", "page")


@respx.mock
async def test_offsite_redirect_is_reported(make_fetcher, clock, sink) -> None:
    mount(respx.mock, {"/": html("", 301, location="https://parked-domains.net/")}, clock=clock)
    page = await make_fetcher().fetch(f"{BASE}/", "homepage")
    assert page.offsite_redirect == "https://parked-domains.net/"
    assert "redirect_offsite" in sink.statuses()
    assert not any("parked-domains" in str(c.request.url) for c in respx.calls)


@respx.mock
async def test_429_retry_after_then_success(make_fetcher, clock) -> None:
    mount(
        respx.mock,
        {
            "/contact/": [
                html("slow down", 429, **{"retry-after": "30"}),
                html(read("contact.html")),
            ]
        },
        clock=clock,
    )
    page = await make_fetcher().fetch(f"{BASE}/contact/", "contact")
    assert page.ok
    assert 30 in clock.sleeps  # Retry-After honoured


@respx.mock
async def test_persistent_5xx_returns_last_response(make_fetcher, clock, sink) -> None:
    mount(respx.mock, {"/about/": html("oops", 503)}, clock=clock)
    page = await make_fetcher().fetch(f"{BASE}/about/", "about")
    assert page.status == 503
    assert sink.statuses().count("http_error") == 3  # 1 + 2 retries, each logged
    assert [s for s in clock.sleeps if s in (2, 4)] == [2, 4]  # exponential backoff


@respx.mock
async def test_network_errors_raise_after_retries(make_fetcher, clock, sink) -> None:
    mount(respx.mock, {"/about/": httpx.ConnectTimeout("t")}, clock=clock)
    with pytest.raises(FetchError, match="timeout"):
        await make_fetcher().fetch(f"{BASE}/about/", "about")
    assert sink.statuses().count("error") == 3


@respx.mock
async def test_page_budget(make_fetcher, clock) -> None:
    mount(respx.mock, clock=clock)
    f = make_fetcher(max_pages=2)
    await f.fetch(f"{BASE}/", "homepage")
    await f.fetch(f"{BASE}/about/", "about")
    with pytest.raises(PageBudgetExceededError):
        await f.fetch(f"{BASE}/contact/", "contact")


@respx.mock
async def test_large_pages_are_truncated(make_fetcher, clock) -> None:
    mount(respx.mock, {"/big/": html("x" * 5000)}, clock=clock)
    page = await make_fetcher(max_bytes=1000).fetch(f"{BASE}/big/", "page")
    assert page.truncated and len(page.content) == 1000


@respx.mock
async def test_polite_delays_between_requests(make_fetcher, clock) -> None:
    mount(respx.mock, clock=clock)
    f = make_fetcher()
    for path in ("/", "/about/", "/contact/", "/write-for-us/"):
        await f.fetch(BASE + path, "page")
    times = [t for t, _ in clock.request_times]
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert len(gaps) == 4 and all(2 <= g <= 5 for g in gaps), gaps


@respx.mock
async def test_js_fallback_only_for_js_pages(make_fetcher, clock) -> None:
    mount(respx.mock, {"/app/": html(read("spa.html"))}, clock=clock)
    renderer = FakeRenderer()
    f = make_fetcher(renderer=renderer)
    page = await f.fetch(f"{BASE}/app/", "page")
    assert page.rendered_js and "rendered" in page.text
    await f.fetch(f"{BASE}/about/", "about")
    assert renderer.calls == [f"{BASE}/app/"]


@respx.mock
async def test_js_fallback_unavailable_keeps_original(make_fetcher, clock) -> None:
    mount(respx.mock, {"/app/": html(read("spa.html"))}, clock=clock)
    page = await make_fetcher(renderer=FakeRenderer(html=None)).fetch(f"{BASE}/app/", "page")
    assert not page.rendered_js and 'id="root"' in page.text


@respx.mock
async def test_charset_decoding(make_fetcher, clock) -> None:
    body = "<html><body><p>Café crème</p></body></html>".encode("latin-1")
    mount(
        respx.mock,
        {
            "/fr/": httpx.Response(
                200, headers={"content-type": "text/html; charset=iso-8859-1"}, content=body
            )
        },
        clock=clock,
    )
    page = await make_fetcher().fetch(f"{BASE}/fr/", "page")
    assert "Café crème" in page.text


@respx.mock
async def test_empty_address_is_not_logged_as_a_request(make_fetcher, sink) -> None:
    with pytest.raises(FetchError, match="not a web address"):
        await make_fetcher().fetch("", "sitemap")
    assert sink.rows == [] and not respx.calls
