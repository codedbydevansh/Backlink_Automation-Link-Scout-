"""ACC-04: a search for "write for us" pages returns their address. Do not throw it away."""

from __future__ import annotations

import httpx
import pytest

from prospector.config import AppConfig
from prospector.crawler.pipeline import crawl_domain
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.discovery.providers.base import SearchPage, SearchProvider, SearchResult
from prospector.discovery.seeds import Seed
from prospector.discovery.service import Candidate, DiscoveryService
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.repositories import Repos

CONFIG = AppConfig(
    niches=["seo"],
    footprints=["write for us"],
    crawl={"min_delay": 0, "max_delay": 0, "max_retries": 0},
    search={"max_pages": 1},
)
INVITE = "<main><h1>Join our authors</h1><p>We accept guest posts. Send your draft.</p></main>"
HTML = {"content-type": "text/html"}


class Provider(SearchProvider):
    name = "fake"

    def __init__(self, *urls: str) -> None:
        self.urls = urls

    async def search(self, query: str, page: int = 1) -> SearchPage:
        return SearchPage(results=[SearchResult(url=u, title="", position=1) for u in self.urls])


@pytest.fixture
def factory(engine):
    return make_session_factory(engine)


def found_url(factory, domain: str = "site.com") -> str | None:
    with session_scope(factory) as s:
        return Repos(s).websites.get(domain).found_url


async def discover(factory, *urls: str, seeds=()) -> None:
    await DiscoveryService(CONFIG, factory, Provider(*urls)).run(seeds=seeds)


@pytest.mark.parametrize(
    ("urls", "kept"),
    [
        (["https://site.com/p/join-us/"], "https://site.com/p/join-us/"),
        (["https://site.com/"], None),  # only the site
        (["https://site.com/a/?utm_source=x&id=3&srsltid=Ab#top"], "https://site.com/a/?id=3"),
        # the first one stays, unless a later one is named like an invitation
        (["https://site.com/a/", "https://site.com/b/"], "https://site.com/a/"),
        (
            ["https://site.com/a/", "https://site.com/write-for-us/"],
            "https://site.com/write-for-us/",
        ),
        (
            ["https://site.com/write-for-us/", "https://site.com/a/"],
            "https://site.com/write-for-us/",
        ),
    ],
)
async def test_the_address_is_kept(factory, urls, kept) -> None:
    await discover(factory, *urls)
    assert found_url(factory) == kept


async def test_known_sites_get_it_too(factory) -> None:
    with session_scope(factory) as s:
        Repos(s).websites.upsert("site.com", status="crawled")
    await discover(factory, "https://site.com/write-for-us/")
    assert found_url(factory) == "https://site.com/write-for-us/"


async def test_seed_lists_can_name_a_page(factory) -> None:
    seeds = [Seed("https://site.com/contribute/", None, "csv"), Seed("other.com", None, "csv")]
    await discover(factory, seeds=seeds)
    assert found_url(factory) == "https://site.com/contribute/"
    assert found_url(factory, "other.com") is None


def test_nothing_strange_is_kept() -> None:
    for value in ("javascript:alert(1)", "ftp://site.com/x", "site.com/x", "file:///etc/passwd"):
        assert Candidate(value, None, "x").page is None


# ------------------------------------------------------------------------- crawling


async def crawl(pages: dict[str, str], found: str | None):
    asked: list[str] = []

    def site(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path in pages:
            return httpx.Response(200, headers=HTML, text=pages[request.url.path])
        return httpx.Response(404, headers=HTML)

    result = await crawl_domain(
        "site.com", CONFIG, "a@b.co", log_fetch=lambda *_: None, found_url=found,
        transport=httpx.MockTransport(site), limiter=DomainRateLimiter(0, 0),
    )  # fmt: skip
    page = result.pages.get("guidelines")
    return page and page.final_url, asked


async def test_the_found_page_is_tried_first() -> None:
    pages = {"/": "<p>Home</p>", "/p/join-us/": INVITE}
    url, asked = await crawl(pages, "https://site.com/p/join-us/")
    assert url == "https://site.com/p/join-us/"
    assert "/write-for-us/" not in asked  # no guessing
    assert (await crawl(pages, None))[0] is None  # nobody links to it


async def test_a_found_page_that_is_something_else_does_not_count() -> None:
    article = (
        "<main><h1>What is guest posting?</h1><p>Guest posting is a way to get links.</p></main>"
    )
    home = '<a href="/contributors/">Contributors</a><a href="/join/">Write for us</a>'
    pages = {"/": home, "/blog/guest-posting/": article, "/join/": INVITE,
             "/contributors/": "<main><h1>Contributors</h1><p>Ann, Bob</p></main>"}  # fmt: skip
    url, _ = await crawl(pages, "https://site.com/blog/guest-posting/")
    assert url == "https://site.com/join/"


async def test_the_usual_names_are_tried_last() -> None:
    home = '<a href="/services/guest-posting/">Guest posting</a>'
    shop = "<main><h1>Guest posting service</h1><p>Order now. Get a quote.</p></main>"
    pages = {"/": home, "/services/guest-posting/": shop, "/write-for-us/": INVITE}
    assert (await crawl(pages, None))[0] == "https://site.com/write-for-us/"
