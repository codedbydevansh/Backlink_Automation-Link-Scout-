from datetime import UTC, datetime
from pathlib import Path

import pytest

from prospector.crawler.html import soup_of
from prospector.extractors.articles import (
    BODY_ZONES,
    extract_article,
    parse_date,
    published_date,
)

SITE = Path(__file__).resolve().parents[1] / "fixtures" / "site"
EXTRACT = Path(__file__).resolve().parents[1] / "fixtures" / "extract"
URL = "https://ledgerlabs.io/2024/03/reconcile-accounts-faster/"


def _zones_page() -> str:
    return (EXTRACT / "article_zones.html").read_text(encoding="utf-8")


def test_fixture_site_article() -> None:
    html = (SITE / "article.html").read_text(encoding="utf-8").replace("{title}", "Alpha Tips")
    art = extract_article("https://examplesite.com/2024/06/a/", html, "examplesite.com")
    assert art.title == "Alpha Tips"
    assert art.published_at == datetime(2024, 6, 10, 10, 0, tzinfo=UTC)
    assert [(lk.url, lk.rel, lk.zone) for lk in art.links] == [
        ("https://twitter.com/growthnotes", [], "nav"),
        ("https://moz.com/learn/seo", [], "body"),
        ("https://ahrefs.com/blog/", ["nofollow"], "body"),
        ("https://guest-author-site.com/", [], "body"),
    ]
    assert art.counts() == (4, 3, 1)
    assert art.counts(BODY_ZONES) == (3, 2, 1)


def test_every_outbound_link_with_rel_and_zone() -> None:
    art = extract_article(URL, _zones_page(), "ledgerlabs.io")
    assert art.title == "How to Reconcile Accounts Faster"
    assert art.published_at == datetime(2024, 3, 5, 3, 0, tzinfo=UTC)  # +05:30 -> UTC
    got = {lk.url: (lk.zone, lk.rel) for lk in art.links}
    assert got == {
        "https://partner-ads.com/": ("header", []),
        "https://twitter.com/ledgerlabs": ("nav", []),
        "https://www.facebook.com/sharer/sharer.php?u=x": ("social", []),
        "https://www.investopedia.com/terms/r/reconciliation.asp": ("body", []),
        "https://quickbooks.intuit.com/": ("body", ["noopener", "sponsored"]),
        "https://xero.com/": ("body", ["ugc"]),  # rel is case-insensitive
        "https://www.reddit.com/r/Accounting/": ("social", []),  # social host in the body
        "https://samlee-cpa.com/": ("bio", []),
        "https://some-affiliate.com/": ("sidebar", []),
        "https://commenter.net/": ("comments", ["external", "nofollow", "ugc"]),
        "https://webdesigner.com/": ("footer", []),
    }
    # same-site links (relative, subdomain) are not outbound
    assert not any("ledgerlabs.io" in lk.url for lk in art.links)
    # body + bio: investopedia (follow), quickbooks (sponsored), xero (ugc), samlee (follow)
    assert art.counts(BODY_ZONES) == (4, 2, 2)
    assert not art.page_nofollow


@pytest.mark.parametrize(
    ("meta", "headers", "expected"),
    [
        ('<meta name="robots" content="index, nofollow">', {}, True),
        ('<meta name="ROBOTS" content="none">', {}, True),
        ('<meta name="googlebot" content="nofollow">', {}, True),
        ('<meta name="robots" content="index, follow">', {}, False),
        ("", {"X-Robots-Tag": "noindex, nofollow"}, True),
        ("", {"x-robots-tag": "googlebot: nofollow"}, True),
        ("", {"x-robots-tag": "unavailable_after: 25 Jun 2030 15:00:00 PST"}, False),
        ("", {"x-robots-tag": "noindex"}, False),
    ],
)
def test_page_level_nofollow(meta, headers, expected) -> None:
    html = _zones_page().replace("<head>", f"<head>{meta}", 1)
    art = extract_article(URL, html, "ledgerlabs.io", headers)
    assert art.page_nofollow is expected
    if expected:
        assert art.counts(BODY_ZONES) == (4, 0, 4)  # every link counts as nofollow


@pytest.mark.parametrize(
    ("head", "url", "expected"),
    [
        (
            '<meta property="article:published_time" content="2024-01-02T03:04:05Z">',
            "https://s.com/p/",
            datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC),
        ),
        (
            '<script type="application/ld+json">{"@graph":[{"@type":"BlogPosting",'
            '"datePublished":"2023-12-31"}]}</script>',
            "https://s.com/p/",
            datetime(2023, 12, 31, tzinfo=UTC),
        ),
        (
            '<span itemprop="datePublished" content="2022-05-06"></span>',
            "https://s.com/p/",
            datetime(2022, 5, 6, tzinfo=UTC),
        ),
        (
            '<time datetime="2021-07-08T09:00:00+02:00">8 July</time>',
            "https://s.com/p/",
            datetime(2021, 7, 8, 7, 0, tzinfo=UTC),
        ),
        ("", "https://s.com/2020/11/my-post/", datetime(2020, 11, 1, tzinfo=UTC)),
        ("", "https://s.com/2020/11/15/my-post/", datetime(2020, 11, 15, tzinfo=UTC)),
        ("", "https://s.com/my-post/", None),
    ],
)
def test_published_date(head, url, expected) -> None:
    assert published_date(soup_of(f"<html><head>{head}</head><body></body></html>"), url) == (
        expected
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Mon, 10 Jun 2024 10:00:00 GMT", datetime(2024, 6, 10, 10, tzinfo=UTC)),
        ("2024-06-10 garbage", datetime(2024, 6, 10, tzinfo=UTC)),
        ("1890-01-01", None),
        ("yesterday", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_date(value, expected) -> None:
    assert parse_date(value) == expected


def test_title_fallbacks() -> None:
    page = "<html><head><title>Fallback Title | Site</title></head><body><p>x</p></body></html>"
    assert extract_article("https://s.com/a/", page, "s.com").title == "Fallback Title"
    page = '<html><head><meta property="og:title" content="OG Title"></head></html>'
    assert extract_article("https://s.com/a/", page, "s.com").title == "OG Title"


def test_related_card_before_the_article_is_not_the_article() -> None:
    page = f"""<body><article class="teaser">A teaser of some other post, long enough to count
    <a href="https://teaser-link.com/">x</a></article>
    <article><h1>Real post</h1><p>{"Body text. " * 40}<a href="https://source.org/">s</a></p>
    </article></body>"""
    art = extract_article("https://a.com/real-post", page, "a.com")
    assert art.title == "Real post"
    assert [lk.url for lk in art.links if lk.zone == "body"] == ["https://source.org/"]


def test_article_without_any_known_container() -> None:
    """Old themes use plain <div>s: the links were found but never counted."""
    text = "A paragraph about posters and their designers. " * 6
    page = f"""<body><div class="menu"><p>{text * 3}<a href="https://menu-link.com/">m</a></p></div>
    <div class="wrap"><div class="c1"><p>{text}<a href="https://artist-one.com/">one</a></p>
    <p>{text}<a href="https://artist-two.com/" rel="nofollow">two</a></p></div>
    <div class="c2"><p>Short</p><a href="https://theme-shop.com/">t</a></div></div></body>"""
    art = extract_article("https://a.com/alien-poster-designs", page, "a.com")
    assert art.domain_counts(BODY_ZONES) == (2, 1, 1)
