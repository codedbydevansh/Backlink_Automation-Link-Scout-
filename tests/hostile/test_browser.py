"""SEC-01: a page in the browser must not reach anything the crawler itself may not reach.

The proxy is always tested. The browser needs ``uv sync --extra browser`` and
``playwright install --only-shell chromium``; CI has both.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from prospector.crawler import js_fallback
from prospector.crawler.guard_proxy import GuardProxy
from prospector.crawler.js_fallback import MAX_HTML, PlaywrightRenderer, RenderError
from tests.hostile.server import HOST, HostileSite


class Inside:
    """A service on this computer: a router page, Redis, a cloud's metadata address..."""

    def __init__(self) -> None:
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                seen.append(self.path)
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b"SECRET")

            do_POST = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", self.port))
        self.udp.setblocking(False)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def udp_seen(self) -> bool:
        try:
            return bool(self.udp.recv(2000))
        except BlockingIOError:
            return False

    def close(self) -> None:
        self.server.shutdown()
        self.udp.close()


@pytest.fixture
def inside():
    service = Inside()
    yield service
    service.close()


@pytest.fixture
def site(inside, monkeypatch):
    server = HostileSite(bombs=False)
    server.inside_port = inside.port
    monkeypatch.setenv("PROSPECTOR_ENV", "test")
    monkeypatch.setenv("PROSPECTOR_TEST_HOSTS", server.hosts)
    yield server
    server.shutdown()


# ------------------------------------------------------------------------- proxy


async def ask(proxy: GuardProxy, text: str) -> bytes:
    port = int(proxy.url.rpartition(":")[2])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(text.replace("\n", "\r\n").encode())
    answer = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    return answer


async def test_the_proxy_passes_ordinary_pages_on(site) -> None:
    async with GuardProxy(5) as proxy:
        head = f"GET http://{HOST}/data.json HTTP/1.1\nHost: {HOST}\nProxy-Connection: x\n\n"
        answer = await ask(proxy, head)
    assert answer.startswith(b"HTTP/1.0 200") and answer.endswith(b"text from the site itself")


@pytest.mark.parametrize(
    "request_line",
    [
        "GET http://127.0.0.1/ HTTP/1.1",
        "GET http://localhost/ HTTP/1.1",
        "GET http://[::1]/ HTTP/1.1",
        "GET http://[::ffff:169.254.169.254]/latest HTTP/1.1",
        "GET http://2130706433/ HTTP/1.1",  # 127.0.0.1 as one number
        "CONNECT 127.0.0.1:443 HTTP/1.1",
        "CONNECT 10.0.0.1:443 HTTP/1.1",
    ],
)
async def test_the_proxy_refuses_the_inside(site, request_line) -> None:
    async with GuardProxy(5) as proxy:
        answer = await ask(proxy, request_line + "\nHost: x\n\n")
        assert answer.startswith((b"HTTP/1.1 403", b"HTTP/1.1 502"))
    assert site.seen == []


@pytest.mark.parametrize(
    "head",
    [
        f"GET http://{HOST}:6379/ HTTP/1.1\n\n",  # not a web port
        f"CONNECT {HOST}:22 HTTP/1.1\n\n",
        f"POST http://{HOST}/ HTTP/1.1\n\n",
        f"GET http://{HOST}/ HTTP/1.1\nContent-Length: 5\n\nhello",
        f"GET http://{HOST}/ HTTP/1.1\nUpgrade: websocket\n\n",
        "GET / HTTP/1.1\n\n",
        "nonsense\n\n",
        "GET http://[bad/ HTTP/1.1\n\n",
    ],
)
async def test_the_proxy_does_nothing_else(site, head) -> None:
    async with GuardProxy(5) as proxy:
        assert (await ask(proxy, head)).startswith((b"HTTP/1.1 4", b"HTTP/1.1 502"))
    assert site.seen == []


async def test_the_proxy_stops_at_a_total_size(site) -> None:
    async with GuardProxy(5, max_total=200_000) as proxy:
        answer = await ask(proxy, f"GET http://{HOST}/endless/ HTTP/1.1\nHost: x\n\n")
    assert len(answer) <= 200_000


# ----------------------------------------------------------------------- browser


@pytest.fixture
def renderer() -> PlaywrightRenderer:
    pytest.importorskip("playwright", reason="needs: uv sync --extra browser")
    return PlaywrightRenderer("ProspectorBot/1.0 (+contact: a@b.co)", timeout_s=20)


async def test_a_page_cannot_reach_the_inside(site, inside, renderer, monkeypatch) -> None:
    proxies: list[GuardProxy] = []

    class Watched(GuardProxy):
        def __init__(self, *args) -> None:
            super().__init__(*args)
            proxies.append(self)

    monkeypatch.setattr(js_fallback, "GuardProxy", Watched)
    html = await renderer.render(f"http://{HOST}/attack/")
    assert "<p>text from the site itself</p>" in html  # its own script ran
    assert "<p>STOLEN" not in html and "SECRET" not in html
    assert inside.seen == [] and not inside.udp_seen()
    assert any("127.0.0.1" in r for r in proxies[0].refused)  # it was tried, and refused
    assert not any(p.startswith(("/collect", "/to-inside-img", "/to-inside-frame"))
                   for p in site.seen)  # fmt: skip


async def test_a_page_that_moves_away_is_not_taken_as_the_site(site, renderer) -> None:
    try:
        html = await renderer.render(f"http://{HOST}/moves-away/")
    except RenderError:
        return
    assert "ok" not in html  # the other page was never loaded


async def test_the_page_is_cut_and_cannot_fake_its_text(site, renderer) -> None:
    html = await renderer.render(f"http://{HOST}/huge/")
    assert "really there" in html and "faked by the page" not in html
    assert len(html) <= MAX_HTML


async def test_a_page_that_keeps_the_browser_busy_is_given_up(site, renderer) -> None:
    renderer.timeout = 4
    started = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017  # the browser's own timeout or ours
        await renderer.render(f"http://{HOST}/busy/")
    assert time.monotonic() - started < 20


async def test_never_without_the_sandbox(site, renderer, monkeypatch) -> None:
    from playwright.async_api import BrowserType

    options = {}
    launch = BrowserType.launch

    async def watched(self, **kw):
        options.update(kw)
        return await launch(self, **kw)

    monkeypatch.setattr(BrowserType, "launch", watched)
    await renderer.render(f"http://{HOST}/data.json")
    assert options["chromium_sandbox"] is True and "--no-sandbox" not in options["args"]
