"""SEC-06, BUG-02: pages that are slow to read, or hold values that cannot exist."""

from __future__ import annotations

import time

import pytest

from prospector.classifier import classify_site
from prospector.crawler.fetcher import FetchedPage
from prospector.crawler.html import MAX_DEPTH, soup_of, visible_text
from prospector.crawler.js_fallback import looks_js_rendered
from prospector.crawler.page_finder import find_site_links, parse_feed, parse_sitemap
from prospector.crawler.pipeline import TooMuchWorkError, cpu_limit
from prospector.crawler.terms import find_scraping_prohibition
from prospector.extractors.site import extract_site

KB = 1024


def read_all(html: str, url: str = "https://hostile.com/a-long-article-name/"):
    """Everything the crawler and the extractors do with a page."""

    def page(address: str) -> FetchedPage:
        headers = {"content-type": "text/html; charset=utf-8"}
        return FetchedPage(address, address, 200, headers, html.encode())

    looks_js_rendered(html)
    find_site_links(html, url, "hostile.com")
    find_scraping_prohibition(visible_text(html))
    root = "https://hostile.com/"
    pages = {"home": page(root), "guidelines": page(root + "write-for-us/"),
             "contact": page(root + "contact/")}  # fmt: skip
    site = extract_site("hostile.com", pages, [page(url)])
    classify_site(site)
    return site


def wrap(body: str, head: str = "") -> str:
    return f"<html><head><title>t</title>{head}</head><body><article>{body}</article></body></html>"


HEAVY = {
    "many small lists": wrap("write for us" + "<ul><li>a</li></ul>" * (100 * KB // 19)),
    "tags in tags in tags": wrap("<div>" * (100 * KB // 5) + "guest post"),
    "unclosed inline tags": wrap("<b><i><font>" * (100 * KB // 12) + "guest post"),
    "addresses written out": wrap("guest post " + "a at a dot " * (100 * KB // 11)),
    "almost e-mail addresses": wrap("guest post " + "a@a." * (100 * KB // 4)),
    "numbers of words": wrap("guest post words " + "1000 " * (100 * KB // 5)),
    "editors": wrap("guest post " + "Editor Aaa Bbb " * (100 * KB // 15)),
    "dots and dashes": wrap("guest post " + "a.-" * (100 * KB // 3)),
}


@pytest.mark.parametrize("name", HEAVY)
def test_heavy_pages_are_read_in_seconds(name) -> None:
    read_all(wrap("warm up"))  # language profiles, compiled patterns
    started = time.process_time()
    read_all(HEAVY[name])
    # 100 KB each; before the fix some needed more than 14 s for a quarter of that
    assert time.process_time() - started < 12


def test_depth_is_cut_where_it_gets_absurd_and_not_before() -> None:
    normal = "<div>" * 100 + "<p>inside</p>" + "</div>" * 100 + "<p>after</p>"
    assert soup_of(normal).get_text() == "insideafter"
    absurd = "<p>before</p>" + "<div>" * (MAX_DEPTH + 50) + "<p>too deep</p>"
    assert soup_of(absurd).get_text() == "before"


def test_too_much_work_for_one_site_is_stopped() -> None:
    import signal

    if not hasattr(signal, "SIGVTALRM"):
        pytest.skip("workers run on Linux; Windows has no such timer")
    started = time.process_time()
    with pytest.raises(TooMuchWorkError), cpu_limit(0.3):
        while True:
            sum(range(1000))
    assert time.process_time() - started < 2
    with cpu_limit(0.3):
        pass
    end = time.process_time() + 0.5
    while time.process_time() < end:  # the timer is off again
        pass


META = '<meta property="article:published_time" content="{}">'
LD = '<script type="application/ld+json">{}</script>'
IMPOSSIBLE = {
    "0000-00-00": META.format("0000-00-00 00:00:00"),
    "31 February": META.format("2023-02-31"),
    "month 13": META.format("2023-13-01T00:00:00"),
    "year 1, time zone ahead": META.format("0001-01-01T00:00:00+05:00"),
    "year 9999, time zone behind": META.format("9999-12-31T23:59:59-05:00"),
    "structured data": LD.format('{"@type":"Article","datePublished":"2023-02-31"}'),
    "structured data, 100,000 levels": LD.format("[" * 100_000),
    "structured data, a number": LD.format('{"@type":"Article","datePublished":20230231}'),
}


@pytest.mark.parametrize("name", IMPOSSIBLE)
def test_an_impossible_date_is_no_date(name) -> None:
    site = read_all(wrap("<p>text</p>", IMPOSSIBLE[name]))
    assert site.articles[0].published_at is None


@pytest.mark.parametrize("path", ["2023/02/31", "2023/2/30", "2021/04/31"])
def test_an_impossible_date_in_the_address(path) -> None:
    site = read_all(wrap("<p>text</p>"), f"https://hostile.com/{path}/a-long-name/")
    assert site.articles[0].published_at is None


def test_xml_attacks() -> None:
    letters = "abcdefghij"
    entities = "".join(
        f'<!ENTITY {b} "{f"&{a};" * 10}">' for a, b in zip(letters, letters[1:], strict=False)
    )
    laughs = f'<!DOCTYPE r [<!ENTITY a "aaaaaaaaaa">{entities}]>'
    sitemap = f'<?xml version="1.0"?>{laughs}<urlset><url><loc>&j;</loc></url></urlset>'
    assert sum(len(u) for u, _ in parse_sitemap(sitemap.encode()).urls) < 100_000
    local = (
        '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        "<rss><channel><item><link>https://hostile.com/a/&x;</link><title>&x;</title></item>"
        "</channel></rss>"
    )
    assert "root:" not in repr(parse_feed(local.encode()))
