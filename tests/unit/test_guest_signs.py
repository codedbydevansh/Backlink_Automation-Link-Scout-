"""ACC-01: only articles with a guest sign count for the observed link policy."""

from __future__ import annotations

import pytest

from prospector.classifier import observed_policy
from prospector.extractors.articles import extract_article
from prospector.extractors.guest_signs import GuestSign, listing_sign

LINKS = "".join(f'<a href="https://partner{i}.com/">partner</a> ' for i in range(4))
TEXT = "A practical guide with many words about building websites for people. " * 6


def article(body: str = "", *, head: str = "", after: str = "", listed=None):
    html = (
        f"<html><head><title>t</title>{head}</head><body><nav><a href='/category/guest-posts/'>"
        f"Guest posts</a></nav><article><h1>Title</h1>{body}<p>{TEXT}{LINKS}</p>{after}</article>"
        "<aside><h3>Guest post by our friends</h3></aside></body></html>"
    )
    return extract_article("https://site.com/a-long-article-name/", html, "site.com", listed=listed)


LD = '<script type="application/ld+json">{}</script>'
BIO = "<div class='author-bio'><p>{}</p></div>"

SIGNS = [
    ("listed under guest posts", article(listed=GuestSign.CATEGORY), GuestSign.CATEGORY),
    (
        "filed under Guest Posts",
        article('<a rel="category tag" href="/category/guest-post/">Guest Post</a>'),
        GuestSign.CATEGORY,
    ),
    (
        "meta section",
        article(head='<meta property="article:section" content="Guest Posts">'),
        GuestSign.CATEGORY,
    ),
    ("intro", article("<p>This is a guest post by Jane Doe from Acme.</p>"), GuestSign.BYLINE),
    ("byline class", article("<span class='byline'>By Guest Contributor</span>"), GuestSign.BYLINE),
    (
        "author link",
        article('<a rel="author" href="/author/guest-writer/">Jane</a>'),
        GuestSign.BYLINE,
    ),
    (
        "structured data",
        article(head=LD.format('{"@type":"Article","author":{"name":"Guest Author"}}')),
        GuestSign.BYLINE,
    ),
    ("outro", article(after="<p>This article was contributed by Sam Roe.</p>"), GuestSign.BYLINE),
    (
        "bio with own site",
        article(after=BIO.format('Jane runs <a href="https://jane.io/">Jane.io</a>.')),
        GuestSign.BIO,
    ),
    (
        "bio under a heading",
        article(
            after='<h3>About the author</h3><p>Jane runs <a href="https://jane.io/">Jane.io</a>.</p>'
        ),
        GuestSign.BIO,
    ),
    (
        "author line at the end",
        article(
            after='<p>Jane Doe is a content writer at <a href="https://jane.io/">Jane.io</a>.</p>'
        ),
        GuestSign.BIO,
    ),
]
NO_SIGN = [
    ("plain staff article", article()),
    (
        "staff bio with a social profile only",
        article(
            after=BIO.format('Tom is our editor. <a href="https://twitter.com/tom">Follow</a>')
        ),
    ),
    ("staff bio without a link", article(after=BIO.format("Tom is our editor in chief."))),
    (
        "article about guest posting",
        article("<p>Guest posting works. A guest author writes for another blog.</p>"),
    ),
    ("guest category only in the menu", article()),
    ("ordinary category", article('<a rel="category tag" href="/category/seo/">SEO</a>')),
]


@pytest.mark.parametrize(("name", "found", "sign"), SIGNS, ids=[s[0] for s in SIGNS])
def test_guest_articles_are_recognised(name, found, sign) -> None:
    assert found.guest_sign == sign


@pytest.mark.parametrize(("name", "found"), NO_SIGN, ids=[s[0] for s in NO_SIGN])
def test_staff_articles_are_not(name, found) -> None:
    assert found.guest_sign is None


def test_links_of_staff_articles_prove_nothing() -> None:
    staff, guest = article(), article(listed=GuestSign.CATEGORY)
    assert observed_policy([staff] * 5).ratio is None
    both = observed_policy([staff] * 5 + [guest])
    assert (both.dofollow, both.articles, both.other_articles) == (4, 1, 5)


@pytest.mark.parametrize(
    ("path", "sign"),
    [
        ("/category/guest-posts/", GuestSign.CATEGORY),
        ("/blog/category/guest-post", GuestSign.CATEGORY),
        ("/tag/guest-blog/", GuestSign.CATEGORY),
        ("/guest-posts/", GuestSign.CATEGORY),
        ("/author/guest/", GuestSign.CONTRIBUTOR),
        ("/author/guest-author/", GuestSign.CONTRIBUTOR),
        ("/contributors/jane-doe/", GuestSign.CONTRIBUTOR),
        ("/category/guest-houses-in-goa/", None),
        ("/author/jane-doe/", None),
        ("/blog/", None),
        ("/how-to-find-guest-posts-for-links/", None),
    ],
)
def test_listing_pages(path, sign) -> None:
    assert listing_sign("https://site.com" + path) == sign
