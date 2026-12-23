"""SEC-02, SEC-06: responses that never end or explode while unpacking."""

from __future__ import annotations

import time
import tracemalloc

import httpx
import pytest

from prospector.crawler.fetcher import MAX_BYTES, Fetcher, FetchError, NonPublicAddressError
from prospector.crawler.netguard import guarded_transport
from prospector.crawler.rate_limiter import DomainRateLimiter
from tests.hostile.server import HOST, HostileSite

MB = 1 << 20


@pytest.fixture(scope="module")
def site():
    server = HostileSite()
    yield server
    server.shutdown()


@pytest.fixture
async def fetch(site, monkeypatch):
    monkeypatch.setenv("PROSPECTOR_ENV", "test")
    monkeypatch.setenv("PROSPECTOR_TEST_HOSTS", site.hosts)
    async with httpx.AsyncClient(transport=guarded_transport(), trust_env=False) as client:
        fetcher = Fetcher(
            client, user_agent="ProspectorBot/1.0 (+contact: a@b.co)",
            limiter=DomainRateLimiter(0, 0), max_retries=0, timeout=0.5,
        )  # fmt: skip
        yield lambda path: fetcher.fetch(f"http://{HOST}{path}", "article")


async def test_a_gzip_bomb_is_unpacked_only_up_to_the_page_limit(fetch) -> None:
    tracemalloc.start()
    page = await fetch("/gzip-200-mb/")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert page.truncated and len(page.content) == MAX_BYTES
    assert peak < 20 * MB, f"{peak / MB:.0f} MB"


@pytest.mark.parametrize("path", ["/gzip-twice/", "/gzip-ten-times/", "/unknown-coding/"])
async def test_a_page_packed_more_than_once_is_refused(fetch, path) -> None:
    tracemalloc.start()
    with pytest.raises(FetchError) as caught:
        await fetch(path)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert not caught.value.temporary  # trying again would not help
    assert peak < 20 * MB


async def test_broken_compression_is_a_bad_page_not_a_crash(fetch) -> None:
    with pytest.raises(FetchError):
        await fetch("/broken-gzip/")


async def test_a_page_that_drips_for_ever_is_given_up(fetch) -> None:
    started = time.monotonic()
    with pytest.raises(FetchError) as caught:
        await fetch("/drip/")
    assert time.monotonic() - started < 5 and "too slow" in str(caught.value)


async def test_an_endless_page_is_cut(fetch) -> None:
    page = await fetch("/endless/")
    assert page.truncated and len(page.content) == MAX_BYTES


async def test_a_redirect_loop_ends(fetch) -> None:
    with pytest.raises(FetchError, match="redirects"):
        await fetch("/loop")


async def test_a_redirect_to_the_inside_is_not_followed(fetch, site) -> None:
    page = await fetch("/inside/")
    assert page.offsite_redirect == "http://127.0.0.1:1/secret"  # reported, never requested


async def test_the_inside_is_refused_directly(site, monkeypatch) -> None:
    async with httpx.AsyncClient(transport=guarded_transport(), trust_env=False) as client:
        fetcher = Fetcher(client, user_agent="x", limiter=DomainRateLimiter(0, 0), max_retries=0)
        port = site.server_address[1]
        for host in ("127.0.0.1", "localhost", "[::1]", "[::ffff:127.0.0.1]"):
            with pytest.raises(NonPublicAddressError):
                await fetcher.fetch(f"http://{host}:{port}/", "homepage")
