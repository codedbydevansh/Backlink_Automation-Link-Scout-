"""Pure crawler pieces: robots cache, rate limiter, JS detection, terms, page finder."""

from __future__ import annotations

import random
import time

import pytest

from prospector.crawler.fetcher import build_user_agent
from prospector.crawler.js_fallback import looks_js_rendered
from prospector.crawler.page_finder import (
    blog_first,
    find_site_links,
    listed_articles,
    looks_like_article,
    parse_feed,
    parse_sitemap,
)
from prospector.crawler.rate_limiter import DomainRateLimiter, RedisRateLimiter
from prospector.crawler.robots import RobotsCache
from prospector.crawler.terms import find_scraping_prohibition
from tests.site_mock import BASE, DOMAIN, FakeClock, read

UA = "ProspectorBot/1.0 (+contact: ops@example.com)"

# ------------------------------------------------------------------ user agent


def test_user_agent_format() -> None:
    assert build_user_agent("ops@example.com") == UA
    with pytest.raises(ValueError):
        build_user_agent("")


# ---------------------------------------------------------------------- robots


class RawFetch:
    def __init__(self, responses: dict[str, tuple[int, str] | Exception]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    async def __call__(self, url: str) -> tuple[int, str]:
        self.calls.append(url)
        r = self.responses[url]
        if isinstance(r, Exception):
            raise r
        return r


async def test_robots_rules_and_cache() -> None:
    fetch = RawFetch({f"{BASE}/robots.txt": (200, read("robots.txt"))})
    cache = RobotsCache(fetch)
    policy = await cache.policy_for(f"{BASE}/write-for-us/")
    assert policy.can_fetch(f"{BASE}/write-for-us/", UA)
    assert not policy.can_fetch(f"{BASE}/private/members-area/", UA)
    assert policy.sitemaps == [f"{BASE}/sitemap_index.xml"]
    await cache.policy_for(f"{BASE}/about/")
    assert fetch.calls == [f"{BASE}/robots.txt"]  # cached per origin


async def test_robots_specific_group_wins() -> None:
    body = "User-agent: *\nAllow: /\n\nUser-agent: ProspectorBot\nDisallow: /\n"
    cache = RobotsCache(RawFetch({f"{BASE}/robots.txt": (200, body)}))
    policy = await cache.policy_for(BASE + "/")
    assert not policy.can_fetch(BASE + "/", UA)


@pytest.mark.parametrize(
    ("response", "allowed", "unreachable"),
    [
        ((404, ""), True, False),
        ((410, ""), True, False),
        ((403, ""), True, False),  # RFC 9309: 4xx = unavailable = allow
        ((429, ""), False, True),
        ((503, ""), False, True),
        (ConnectionError("dns"), False, True),
    ],
)
async def test_robots_status_rules(response, allowed: bool, unreachable: bool) -> None:
    cache = RobotsCache(RawFetch({f"{BASE}/robots.txt": response}))
    policy = await cache.policy_for(BASE + "/")
    assert policy.can_fetch(BASE + "/", UA) is allowed
    assert bool(policy.unreachable_reason) is unreachable


async def test_robots_cache_expires_and_is_per_origin() -> None:
    now = [0.0]
    fetch = RawFetch(
        {
            f"{BASE}/robots.txt": (404, ""),
            f"https://www.{DOMAIN}/robots.txt": (404, ""),
        }
    )
    cache = RobotsCache(fetch, ttl_seconds=100, clock=lambda: now[0])
    await cache.policy_for(BASE + "/a")
    await cache.policy_for(f"https://www.{DOMAIN}/a")
    now[0] = 150
    await cache.policy_for(BASE + "/b")
    assert fetch.calls == [
        f"{BASE}/robots.txt",
        f"https://www.{DOMAIN}/robots.txt",
        f"{BASE}/robots.txt",
    ]


async def test_crawl_delay_read() -> None:
    cache = RobotsCache(RawFetch({f"{BASE}/robots.txt": (200, "User-agent: *\nCrawl-delay: 9\n")}))
    assert (await cache.policy_for(BASE)).crawl_delay(UA) == 9.0


# ---------------------------------------------------------------- rate limiter


async def test_rate_limiter_gaps_between_2_and_5_seconds() -> None:
    clock = FakeClock()
    limiter = clock.limiter()
    times = []
    for _ in range(20):
        await limiter.wait(DOMAIN)
        times.append(clock.now)
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert all(2 <= g <= 5 for g in gaps), gaps
    assert len(set(round(g, 3) for g in gaps)) > 5  # random, not constant


async def test_rate_limiter_is_per_domain_and_respects_elapsed_time() -> None:
    clock = FakeClock()
    limiter = clock.limiter()
    assert await limiter.wait("a.com") == 0
    assert await limiter.wait("b.com") == 0  # other domain: no wait
    clock.now += 10  # time already passed
    assert await limiter.wait("a.com") == 0


async def test_crawl_delay_overrides_random_gap() -> None:
    clock = FakeClock()
    limiter = clock.limiter()
    limiter.set_crawl_delay(DOMAIN, 12)
    await limiter.wait(DOMAIN)
    assert await limiter.wait(DOMAIN) == pytest.approx(12)


def test_rate_limiter_validates() -> None:
    with pytest.raises(ValueError):
        DomainRateLimiter(5, 2, rng=random.Random())


# -------------------------------------------------------------- JS detection


def test_js_detection() -> None:
    assert looks_js_rendered(read("spa.html"))
    assert not looks_js_rendered(read("home.html"))
    assert looks_js_rendered("<html><body><script>x()</script></body></html>")
    assert not looks_js_rendered("<html><body><p>Short page, no scripts.</p></body></html>")


# ----------------------------------------------------------------------- terms


@pytest.mark.parametrize(
    "sentence",
    [
        "You may not use any robot, spider, scraper or other automated means to access the "
        "Site for any purpose without our express written permission.",
        "Scraping of this website is strictly prohibited.",
        "You agree not to use automated systems or data mining tools on the Service.",
        "Crawling the site without prior written consent is forbidden.",
        "Do not use bots to harvest content from our pages.",
    ],
)
def test_terms_prohibitions_detected(sentence: str) -> None:
    text = f"Welcome to our terms. {sentence} Thanks for reading."
    assert find_scraping_prohibition(text) == sentence


@pytest.mark.parametrize(
    "text",
    [
        "You must not use this site for any unlawful purpose.",
        "Search engines may index our public pages as described in our robots.txt file.",
        "We use cookies. Our editors write about web crawlers and SEO.",
        "We do not sell your personal data.",
    ],
)
def test_terms_benign_text(text: str) -> None:
    assert find_scraping_prohibition(text) is None


def test_terms_fixtures() -> None:
    from prospector.crawler.html import visible_text

    assert find_scraping_prohibition(visible_text(read("terms_ok.html"))) is None
    evidence = find_scraping_prohibition(visible_text(read("terms_forbid.html")))
    assert evidence.startswith("You may not use any robot, spider, scraper")


# ----------------------------------------------------------------- page finder


def test_find_site_links_on_homepage() -> None:
    links = find_site_links(read("home.html"), BASE + "/", DOMAIN)
    assert links.guidelines == [f"{BASE}/write-for-us/"]  # the guest-post category is not
    assert links.contact == [f"{BASE}/contact/"]
    assert links.about == [f"{BASE}/about/"]
    assert links.terms[0] == f"{BASE}/terms-of-service/"
    assert links.guest_listings == [f"{BASE}/category/guest-posts/"]
    assert links.feeds == [f"{BASE}/feed/"]  # comments feed excluded
    assert f"{BASE}/2024/05/homepage-article-on-local-seo/" in links.articles
    every = links.guidelines + links.contact + links.about + links.articles
    assert not any("twitter.com" in u or u.endswith(".pdf") for u in every)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{BASE}/2024/06/short/", True),
        (f"{BASE}/how-to-build-topical-authority/", True),
        (f"{BASE}/blog/how-to-build-topical-authority", True),
        (f"{BASE}/category/guest-posts/", False),
        (f"{BASE}/tag/seo-tips-and-tricks/", False),
        (f"{BASE}/author/jane-guest-writer/", False),
        (f"{BASE}/write-for-us/", False),
        (f"{BASE}/about/", False),
        (f"{BASE}/wp-content/uploads/a-b-c-d.png", False),
        (f"{BASE}/pricing/", False),
        (f"{BASE}/?p=123", False),
        ("https://other.com/2024/06/some-other-post/", False),
    ],
)
def test_looks_like_article(url: str, expected: bool) -> None:
    assert looks_like_article(url, DOMAIN) is expected


def test_listing_links() -> None:
    urls = listed_articles(
        read("category-guest-posts.html"), f"{BASE}/category/guest-posts/", DOMAIN
    )
    assert urls == [
        f"{BASE}/2024/06/guest-post-alpha-seo-tips/",
        f"{BASE}/2024/06/guest-post-beta-content-strategy/",
        f"{BASE}/2024/05/guest-post-gamma-ppc-mistakes/",
    ]


def test_parse_rss_and_atom() -> None:
    items = parse_feed(read("feed.xml"))
    assert items[0].url.endswith("/2024/07/delta-analytics-dashboards-guide/")
    assert items[0].author == "Guest Author"
    assert items[-1].url.endswith("/2023/01/an-old-marketing-post/")
    atom = parse_feed(read("atom.xml"))
    assert [i.url for i in atom] == [
        "https://atomsite.io/2024/02/newer-atom-entry-post/",
        "https://atomsite.io/2023/02/older-atom-entry-post/",
    ]


def test_parse_sitemaps() -> None:
    index = parse_sitemap(read("sitemap_index.xml"))
    assert index.children[0] == f"{BASE}/post-sitemap.xml"  # posts first
    urlset = parse_sitemap(read("post-sitemap.xml"))
    assert urlset.urls[0][0].endswith("/category/guest-posts/")  # newest first
    assert urlset.urls[1][0].endswith("/2024/08/newest-sitemap-only-post/")
    assert urlset.children == []


def test_redis_limiter_keeps_the_gap_between_two_jobs(conn) -> None:
    """Each job builds its own limiter; the gap must survive that."""
    first = RedisRateLimiter(conn, 2, 2)
    assert first._take_slot("a.com", 2) == 0
    waiting = RedisRateLimiter(conn, 2, 2)._take_slot("a.com", 2)
    assert 1.5 < waiting <= 2.1
    assert RedisRateLimiter(conn, 2, 2)._take_slot("other.com", 2) == 0


async def test_redis_limiter_really_waits(conn) -> None:
    started = time.monotonic()
    for _ in range(3):  # a new limiter per request, as with separate jobs
        await RedisRateLimiter(conn, 0.2, 0.2).wait("a.com")
    assert time.monotonic() - started >= 0.4


async def test_longest_crawl_delay_of_a_site_wins() -> None:
    clock = FakeClock()
    limiter = clock.limiter(2, 2)
    limiter.set_crawl_delay("a.com", 10)
    limiter.set_crawl_delay("a.com", 4)  # another host of the same site
    limiter.set_crawl_delay("a.com", None)
    await limiter.wait("a.com")
    assert await limiter.wait("a.com") == 10


def test_product_pages_are_not_articles() -> None:
    """Seen in the first full run: these were sampled instead of blog posts."""
    for path in (
        "/features/email-marketing/rss-to-email",
        "/services/android-app-development/",
        "/templates/education-progress-board/",
        "/widget/window-popup-widgets/",
        "/web-stories/prebid-self-serve-guide/",
    ):
        assert not looks_like_article(f"{BASE}{path}", DOMAIN), path
    for path in ("/blog/how-to-pick-features/", "/customer-service-tips-for-shops/"):
        assert looks_like_article(f"{BASE}{path}", DOMAIN), path


def test_blog_posts_are_sampled_first() -> None:
    urls = ["/our-long-company-page/", "/2026/05/a-dated-post/", "/blog/a-real-post/"]
    assert blog_first(urls) == [urls[1], urls[2], urls[0]]


def test_a_listing_page_does_not_vouch_for_the_articles_in_its_sidebar() -> None:
    page = """<nav><a href="/our-own-company-news/">News</a></nav><main>
    <h2><a href="/a-real-guest-article/">Guest one</a></h2>
    <div class="sidebar"><h3><a href="/recent-staff-article-here/">Recent</a></h3></div></main>
    <aside><h3><a href="/popular-staff-article-here/">Popular</a></h3></aside>"""
    url = "https://site.com/category/guest-posts/"
    assert listed_articles(page, url, "site.com") == ["https://site.com/a-real-guest-article/"]


def test_feed_items_of_guests_are_recognised() -> None:
    items = parse_feed(
        """<rss><channel>
        <item><link>https://s.com/a/</link><category>Guest Post</category></item>
        <item><link>https://s.com/b/</link><creator>Guest Author</creator></item>
        <item><link>https://s.com/c/</link><creator>Tom</creator><category>SEO</category></item>
        </channel></rss>"""
    )
    assert {i.url[-2]: i.by_guest for i in items} == {"a": True, "b": True, "c": False}
