import pytest

from prospector.domain_utils import (
    InvalidDomainError,
    is_same_site,
    normalise_domain,
    normalise_url,
    try_normalise_domain,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://WWW.Site.co.in/blog/", "site.co.in"),
        ("http://example.com", "example.com"),
        ("example.com", "example.com"),
        ("EXAMPLE.COM/", "example.com"),
        ("//cdn.example.com/x.js", "example.com"),
        ("https://www.example.com:8443/path?q=1#frag", "example.com"),
        ("https://user:pw@example.com/", "example.com"),
        ("https://blog.example.com/write-for-us", "example.com"),
        ("https://a.b.c.example.co.uk/", "example.co.uk"),
        ("https://example.com.", "example.com"),
        ("  https://example.org/  ", "example.org"),
        # private PSL suffixes: each hosted blog is its own site
        ("https://someblog.blogspot.com/2024/01/post.html", "someblog.blogspot.com"),
        ("https://user.github.io/", "user.github.io"),
        # IDN -> punycode
        ("https://Bücher.de/kontakt", "xn--bcher-kva.de"),
        ("https://www.münchen.de", "xn--mnchen-3ya.de"),
        ("xn--mnchen-3ya.de", "xn--mnchen-3ya.de"),
    ],
)
def test_normalise_domain(raw: str, expected: str) -> None:
    assert normalise_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "http://",
        "localhost",
        "http://localhost:8000",
        "192.168.0.1",
        "http://[::1]/",
        "not a domain",
        "https://com",
        "mailto:",
    ],
)
def test_normalise_domain_rejects(raw: str) -> None:
    with pytest.raises(InvalidDomainError):
        normalise_domain(raw)
    assert try_normalise_domain(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HTTPS://WWW.Example.COM/Blog/", "https://www.example.com/Blog"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("http://example.com:8080/a", "http://example.com:8080/a"),
        ("https://example.com/a?utm_source=x&id=3#top", "https://example.com/a?id=3"),
        ("https://example.com/a?fbclid=abc", "https://example.com/a"),
        ("//example.com/x", "https://example.com/x"),
        ("https://Bücher.de/x", "https://xn--bcher-kva.de/x"),
    ],
)
def test_normalise_url(raw: str, expected: str) -> None:
    assert normalise_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://example.com/file",
        "javascript:void(0)",
        "mailto:a@example.com",
        "tel:+123",
        "https://",
        "https://example.com:abc/",
    ],
)
def test_normalise_url_rejects(raw: str) -> None:
    with pytest.raises(InvalidDomainError):
        normalise_url(raw)


def test_is_same_site() -> None:
    assert is_same_site("https://blog.example.com/post", "example.com")
    assert is_same_site("https://www.example.com", "https://example.com/")
    assert not is_same_site("https://example.org", "example.com")
    assert not is_same_site("https://notexample.com", "example.com")
    assert not is_same_site("garbage", "example.com")


@pytest.mark.parametrize(
    ("host", "domain"),
    [
        ("https://straße.de/", "xn--strae-oqa.de"),  # BUG-07: strasse.de is another site
        ("BÜCHER.de", "xn--bcher-kva.de"),
        ("例え.jp", "xn--r8jz45g.jp"),
        ("i❤.ws", "xn--i-7iq.ws"),  # only the old standard knows it
        ("my_site.example.com", "example.com"),
    ],
)
def test_international_names(host, domain) -> None:
    assert normalise_domain(host) == domain
