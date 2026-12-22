"""The crawler must never connect to this machine or the local network."""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpcore
import httpx
import pytest

from prospector.crawler import js_fallback, netguard
from prospector.crawler.fetcher import Fetcher, NonPublicAddressError
from prospector.crawler.netguard import (
    PrivateAddressError,
    guarded_transport,
    is_public_address,
    resolve_public,
)
from prospector.crawler.rate_limiter import DomainRateLimiter


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.1", "169.254.169.254", "0.0.0.0",
        "100.64.0.1", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1%eth0", "fd00::1",
        "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "nonsense",
    ],
)  # fmt: skip
def test_non_public_addresses(address: str) -> None:
    assert not is_public_address(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses(address: str) -> None:
    assert is_public_address(address)


@pytest.fixture
def server():
    """A server on this machine that records what reaches it."""
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            if self.path == "/go":
                self.send_response(302)
                self.send_header("location", f"http://127.0.0.1:{self.server.server_port}/secret")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>internal</html>")

        def log_message(self, *args) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_port, hits
    httpd.shutdown()
    httpd.server_close()


async def test_loopback_is_refused_before_connecting(server) -> None:
    port, hits = server
    async with httpx.AsyncClient(transport=guarded_transport()) as client:
        fetcher = Fetcher(client, user_agent="Bot (+contact: a@b.co)",
                          limiter=DomainRateLimiter(0, 0))  # fmt: skip
        for host in ("127.0.0.1", "localhost"):
            with pytest.raises(NonPublicAddressError):
                await fetcher.fetch(f"http://{host}:{port}/admin", "homepage")
    assert hits == []


async def test_redirect_to_a_private_address_is_refused(server, monkeypatch) -> None:
    """The first host is allowed, the redirect target is not: every hop is checked."""
    port, hits = server
    monkeypatch.setenv("PROSPECTOR_ENV", "test")
    monkeypatch.setenv("PROSPECTOR_TEST_HOSTS", f"allowed-site.com=127.0.0.1:{port}")
    async with httpx.AsyncClient(transport=guarded_transport(), follow_redirects=True) as client:
        assert (await client.get("http://allowed-site.com/")).status_code == 200
        with pytest.raises(PrivateAddressError):
            await client.get("http://allowed-site.com/go")
    assert hits == ["/", "/go"]  # "/secret" was never requested


def test_test_hosts_are_ignored_outside_tests(monkeypatch) -> None:
    monkeypatch.setenv("PROSPECTOR_TEST_HOSTS", "evil.com=127.0.0.1:80")
    assert netguard.test_hosts() == {}
    monkeypatch.setenv("PROSPECTOR_ENV", "production")
    assert netguard.test_hosts() == {}


def _dns(monkeypatch, *addresses: str) -> None:
    async def getaddrinfo(self, host, port, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    monkeypatch.setattr("asyncio.base_events.BaseEventLoop.getaddrinfo", getaddrinfo)


async def test_one_private_answer_is_enough_to_refuse(monkeypatch) -> None:
    _dns(monkeypatch, "93.184.216.34", "10.0.0.5")
    with pytest.raises(PrivateAddressError, match="10.0.0.5"):
        await resolve_public("rebind.com", 443)


async def test_unknown_host_is_an_ordinary_network_error(monkeypatch) -> None:
    async def fail(self, *args, **kw):
        raise socket.gaierror("no such host")

    monkeypatch.setattr("asyncio.base_events.BaseEventLoop.getaddrinfo", fail)
    with pytest.raises(httpcore.ConnectError):
        await resolve_public("missing.com", 443)


@pytest.mark.parametrize(
    ("method", "url", "allowed"),
    [
        ("GET", "https://site.com/app.js", True),
        ("POST", "https://site.com/collect", False),
        ("GET", "http://127.0.0.1/", False),
        ("GET", "file:///etc/passwd", False),
    ],
)
async def test_browser_requests_follow_the_same_rules(monkeypatch, method, url, allowed) -> None:
    async def is_public(target: str) -> bool:
        return "127.0.0.1" not in target

    monkeypatch.setattr(js_fallback, "is_public_url", is_public)

    class Route:
        outcome = None
        request = type("Request", (), {"method": method, "url": url})()

        async def continue_(self) -> None:
            self.outcome = True

        async def abort(self) -> None:
            self.outcome = False

    route = Route()
    await js_fallback.guard_route(route)
    assert route.outcome is allowed
