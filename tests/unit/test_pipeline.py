"""Whole-site crawl against the fixture site (respx + fake clock)."""

from __future__ import annotations

import httpx
import pytest
import respx
from sqlalchemy import select

from prospector.config import AppConfig, CrawlConfig
from prospector.crawler.pipeline import TransientCrawlError, crawl_domain, crawl_site
from prospector.queue.jobs import WorkerContext
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import CrawlLog, SiteStatus
from prospector.storage.repositories import Repos
from tests.site_mock import BASE, DOMAIN, FakeClock, html, mount, read, text

EMAIL = "ops@example.com"


def make_config(**crawl) -> AppConfig:
    return AppConfig(
        niches=["seo"],
        footprints=["write for us"],
        crawl=CrawlConfig(**{"max_retries": 1, "max_pages_per_site": 25, **crawl}),
    )


class Sink:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    def __call__(self, *row) -> None:
        self.rows.append(row)


async def crawl(clock: FakeClock, sink: Sink | None = None, **crawl_cfg):
    return await crawl_domain(
        DOMAIN,
        make_config(**crawl_cfg),
        EMAIL,
        log_fetch=sink or Sink(),
        limiter=clock.limiter(),
        sleep=clock.sleep,
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def requested(path: str) -> bool:
    return any(str(c.request.url) == BASE + path for c in respx.calls)


@respx.mock
async def test_full_site_crawl(clock) -> None:
    mount(respx.mock, clock=clock)
    sink = Sink()
    res = await crawl(clock, sink)

    assert res.status == SiteStatus.CRAWLED and res.reason is None
    assert res.http_status == 200 and res.base_url == BASE
    assert set(res.pages) == {"home", "terms", "guidelines", "contact", "about"}
    assert res.pages["guidelines"].final_url == f"{BASE}/write-for-us/"
    # 3 from the guest-post category, then the feed fills up to 5
    assert res.article_source == "guest-listing"
    assert [p.final_url for p in res.articles] == [
        f"{BASE}/2024/06/guest-post-alpha-seo-tips/",
        f"{BASE}/2024/06/guest-post-beta-content-strategy/",
        f"{BASE}/2024/05/guest-post-gamma-ppc-mistakes/",
        f"{BASE}/2024/07/delta-analytics-dashboards-guide/",
        f"{BASE}/2024/06/epsilon-link-building-myths/",
    ]
    assert not requested("/private/members-area/")  # disallowed, never fetched
    assert not requested("/sitemap_index.xml")  # not needed: feed was enough

    # politeness: only GETs, robots first, every gap 2-5 s
    assert all(c.request.method == "GET" for c in respx.calls)
    assert str(respx.calls[0].request.url) == f"{BASE}/robots.txt"
    times = [t for t, _ in clock.request_times]
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert gaps and all(2 <= g <= 5 for g in gaps), gaps
    # every request logged
    assert len(sink.rows) == len(respx.calls)
    assert res.pages_fetched == len(respx.calls) - 1  # robots.txt is not a "page"


@respx.mock
async def test_sitemap_used_when_no_listing_or_feed(clock) -> None:
    home = (
        read("home.html")
        .replace('href="/category/guest-posts/"', 'href="/blog/"')
        .replace("https://examplesite.com/feed/", "https://examplesite.com/nofeed/")
    )
    mount(respx.mock, {"/": html(home)}, clock=clock)
    res = await crawl(clock, sample_articles=3)
    assert res.article_source == "sitemap"
    assert res.articles[0].final_url == f"{BASE}/2024/08/newest-sitemap-only-post/"
    assert requested("/sitemap_index.xml") and requested("/post-sitemap.xml")


@respx.mock
async def test_terms_forbidding_scraping_skips_site(clock) -> None:
    mount(respx.mock, {"/terms-of-service/": html(read("terms_forbid.html"))}, clock=clock)
    res = await crawl(clock)
    assert res.status == SiteStatus.SKIPPED
    assert "terms of service forbid" in res.reason
    assert res.evidence.startswith("You may not use any robot, spider, scraper")
    assert not requested("/write-for-us/") and not res.articles


@respx.mock
async def test_robots_disallow_all_skips_site(clock) -> None:
    mount(respx.mock, {"/robots.txt": text("User-agent: *\nDisallow: /\n")}, clock=clock)
    res = await crawl(clock)
    assert res.status == SiteStatus.SKIPPED and "robots.txt disallows" in res.reason
    assert [str(c.request.url) for c in respx.calls] == [f"{BASE}/robots.txt"]


@respx.mock
async def test_robots_disallow_for_our_bot_only(clock) -> None:
    body = "User-agent: *\nAllow: /\n\nUser-agent: ProspectorBot\nDisallow: /\n"
    mount(respx.mock, {"/robots.txt": text(body)}, clock=clock)
    assert (await crawl(clock)).status == SiteStatus.SKIPPED


@respx.mock
async def test_disallowed_guidelines_page_is_skipped_not_site(clock) -> None:
    body = "User-agent: *\nDisallow: /write-for-us/\n"
    mount(respx.mock, {"/robots.txt": text(body)}, clock=clock)
    res = await crawl(clock)
    assert res.status == SiteStatus.CRAWLED
    assert "guidelines" not in res.pages and not requested("/write-for-us/")


@pytest.mark.parametrize(("code", "status"), [(403, SiteStatus.BLOCKED), (404, SiteStatus.FAILED)])
@respx.mock
async def test_homepage_errors(clock, code: int, status: SiteStatus) -> None:
    mount(respx.mock, {"/": html("no", code)}, clock=clock)
    res = await crawl(clock)
    assert res.status == status and str(code) in res.reason


@respx.mock
async def test_unreachable_site_is_transient(clock) -> None:
    respx.get(url__regex=r".*").mock(side_effect=httpx.ConnectError("dns failure"))
    with pytest.raises(TransientCrawlError):
        await crawl(clock)


@respx.mock
async def test_robots_5xx_is_transient(clock) -> None:
    mount(respx.mock, {"/robots.txt": text("err", 503)}, clock=clock)
    with pytest.raises(TransientCrawlError, match="robots.txt"):
        await crawl(clock)


@respx.mock
async def test_offsite_homepage_redirect_skips(clock) -> None:
    mount(respx.mock, {"/": html("", 301, location="https://brand-new-name.com/")}, clock=clock)
    res = await crawl(clock)
    assert res.status == SiteStatus.SKIPPED and "brand-new-name.com" in res.reason


@respx.mock
async def test_huge_crawl_delay_skips(clock) -> None:
    mount(respx.mock, {"/robots.txt": text("User-agent: *\nCrawl-delay: 600\n")}, clock=clock)
    res = await crawl(clock)
    assert res.status == SiteStatus.SKIPPED and "Crawl-delay" in res.reason


@respx.mock
async def test_page_cap(clock) -> None:
    mount(respx.mock, clock=clock)
    res = await crawl(clock, max_pages_per_site=4)
    assert res.status == SiteStatus.CRAWLED and res.budget_exhausted
    assert res.pages_fetched == 4
    assert len(respx.calls) == 5  # robots + 4 pages


# --------------------------------------------------------------- RQ handler


@respx.mock
def test_crawl_site_handler_stores_outcome(engine) -> None:
    mount(respx.mock)  # real clock: config delays are 0 so the test stays fast
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        wid = Repos(s).websites.upsert(DOMAIN, status="new")
    cfg = make_config(min_delay=0, max_delay=0, js_fallback=False)
    ctx = WorkerContext(cfg, factory, redis=None, handler=crawl_site, contact_email=EMAIL)

    outcome = crawl_site(DOMAIN, "run-x", ctx)
    assert outcome == "crawled: ok"
    with session_scope(factory) as s:
        site = Repos(s).websites.get(DOMAIN)
        assert site.status == "crawled" and site.http_status == 200
        assert site.last_crawled is not None and site.skip_reason is None
        logs = s.execute(select(CrawlLog).where(CrawlLog.website_id == wid)).scalars().all()
    fetches = [row for row in logs if row.stage not in ("extract", "classify", "store")]
    assert len(fetches) == len(respx.calls)  # one row per HTTP request
    # ... plus one row per processing stage, with timing
    stages = [(row.stage, row.status) for row in logs[len(fetches) :]]
    assert stages == [("extract", "ok"), ("classify", "ok"), ("store", "ok")]
    assert all(row.duration_ms is not None for row in logs)
    assert {row.run_id for row in logs} == {"run-x"}
    assert logs[0].stage == "robots" and logs[0].url == f"{BASE}/robots.txt"


@respx.mock
def test_crawl_site_records_skip_evidence(engine) -> None:
    mount(respx.mock, {"/terms-of-service/": html(read("terms_forbid.html"))})
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        Repos(s).websites.upsert(DOMAIN, status="new")
    cfg = make_config(min_delay=0, max_delay=0, js_fallback=False)
    ctx = WorkerContext(cfg, factory, redis=None, handler=crawl_site, contact_email=EMAIL)
    crawl_site(DOMAIN, "run-y", ctx)
    with session_scope(factory) as s:
        site = Repos(s).websites.get(DOMAIN)
        assert site.status == "skipped"
        assert "You may not use any robot, spider, scraper" in site.skip_reason


def test_crawl_site_requires_contact_email(engine) -> None:
    from prospector.config import ConfigError

    ctx = WorkerContext(make_config(), make_session_factory(engine), None, crawl_site, None)
    with pytest.raises(ConfigError, match="USER_AGENT_CONTACT_EMAIL"):
        crawl_site(DOMAIN, "r", ctx)


@respx.mock
def test_crawl_site_stores_extracted_data(engine) -> None:
    mount(respx.mock)
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        wid = Repos(s).websites.upsert(DOMAIN, status="new")
    cfg = make_config(min_delay=0, max_delay=0, js_fallback=False)
    ctx = WorkerContext(cfg, factory, redis=None, handler=crawl_site, contact_email=EMAIL)

    assert crawl_site(DOMAIN, "run-z", ctx) == "crawled: ok"
    # a second crawl updates rows; it never duplicates them
    assert crawl_site(DOMAIN, "run-z2", ctx) == "crawled: ok"

    with session_scope(factory) as s:
        repos = Repos(s)
        site = repos.websites.get(DOMAIN)
        assert (site.site_name, site.language, site.country) == ("Growth Notes", "en", "India")

        [page] = repos.guest_post_pages.for_site(wid)
        assert page.url == page.source_url == f"{BASE}/write-for-us/"
        assert page.accepted_topics == ["SEO", "content marketing", "PPC", "analytics"]
        assert page.word_count_rule == "min 1200 words"
        assert (page.pricing, page.pricing_source_text) == ("free", "Guest posting is free.")
        assert "1,200 words" in page.guidelines_summary

        contacts = {(c.type, c.value): c.source_url for c in repos.contacts.for_site(wid)}
        assert contacts == {
            ("email", "hello@examplesite.com"): f"{BASE}/contact/",
            ("email", "editor@examplesite.com"): f"{BASE}/write-for-us/",
            ("form", f"{BASE}/contact/"): f"{BASE}/contact/",
            ("social", "https://twitter.com/growthnotes"): f"{BASE}/",
        }

        articles = repos.sample_articles.for_site(wid)
        assert len(articles) == 5
        first = next(a for a in articles if a.url.endswith("/guest-post-alpha-seo-tips/"))
        assert first.title == "Guest Post Alpha Seo Tips"
        assert first.published_at.year == 2024
        # body + author-bio links only; the nav Twitter link is stored but not counted
        assert (first.outbound_links, first.dofollow_links, first.nofollow_links) == (3, 2, 1)
        assert {lk["url"]: (lk["zone"], lk["rel"]) for lk in first.links} == {
            "https://twitter.com/growthnotes": ("nav", []),
            "https://moz.com/learn/seo": ("body", []),
            "https://ahrefs.com/blog/": ("body", ["nofollow"]),
            "https://guest-author-site.com/": ("body", []),
        }

        # 5 articles x (moz + guest-author followed, ahrefs nofollow) = 10/15 dofollow
        policy = repos.link_policies.get(wid)
        assert policy.stated_policy == "dofollow"
        assert policy.stated_evidence == (
            "We allow one dofollow link to your website in the author bio."
        )
        assert (policy.observed_dofollow, policy.observed_nofollow) == (10, 5)
        assert policy.observed_ratio == pytest.approx(2 / 3)
        assert policy.final_label == "mixed"  # observed wins over stated
        assert policy.confidence == 0.5 and policy.needs_review is True


@respx.mock
def test_skipped_site_gets_no_extraction(engine) -> None:
    mount(respx.mock, {"/terms-of-service/": html(read("terms_forbid.html"))})
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        wid = Repos(s).websites.upsert(DOMAIN, status="new")
    cfg = make_config(min_delay=0, max_delay=0, js_fallback=False)
    crawl_site(DOMAIN, "run-s", WorkerContext(cfg, factory, None, crawl_site, EMAIL))
    with session_scope(factory) as s:
        repos = Repos(s)
        assert repos.websites.get(DOMAIN).site_name is None
        assert repos.contacts.for_site(wid) == []
        assert repos.guest_post_pages.for_site(wid) == []
        assert repos.sample_articles.for_site(wid) == []


@respx.mock
async def test_soft_404_guidelines_page_is_not_stored(clock) -> None:
    from prospector.crawler.pipeline import extract_result

    # no write-for-us link on the homepage, and the fallback path returns a generic page
    home = read("home.html").replace('<a href="/write-for-us/">Write for Us</a>', "")
    mount(respx.mock, {"/": html(home), "/write-for-us/": html("<main><h1>Blog</h1></main>")})
    res = await crawl(clock)
    assert "guidelines" in res.pages  # fetched (200) ...
    extraction = extract_result(res)
    assert extraction.guidelines is None  # ... but it isn't a guidelines page
    assert not any("write-for-us" in c.source_url for c in extraction.contacts)
