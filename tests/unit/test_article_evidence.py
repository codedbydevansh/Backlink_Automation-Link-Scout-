"""ACC-05 to ACC-11: what guest articles prove, and how much it is worth."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from prospector.classifier.final import classify
from prospector.classifier.observed import observed_policy
from prospector.classifier.stated import StatedResult
from prospector.config import AppConfig
from prospector.crawler.pipeline import crawl_domain, extract_result, store_result
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.extractors.articles import BODY_ZONES, extract_article
from prospector.extractors.guest_signs import GuestSign
from prospector.outputs.sites import explain_label
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import FinalLabel, StatedPolicy, utcnow
from prospector.storage.repositories import Repos

SILENT = StatedResult(StatedPolicy.NOT_MENTIONED)
NOW = datetime(2026, 6, 1, tzinfo=UTC)
CONFIG = AppConfig(
    niches=["seo"],
    footprints=["write for us"],
    crawl={"min_delay": 0, "max_delay": 0, "max_retries": 0},
)


def links(prefix: str, n: int, rel: str = "") -> str:
    attr = f' rel="{rel}"' if rel else ""
    return "".join(f'<a{attr} href="https://{prefix}{i}.com/">x</a> ' for i in range(n))


def html(body: str = "", bio: str = "", head: str = "", days_ago: int | None = 30) -> str:
    if days_ago is not None:
        date = (NOW - timedelta(days=days_ago)).isoformat()
        head += f'<meta property="article:published_time" content="{date}">'
    return (
        f"<html><head>{head}</head><body><article><h1>T</h1><p>{'word ' * 30}{body}</p></article>"
        f'<div class="author-bio"><p>Jane is a writer. {bio}</p></div></body></html>'
    )


def article(n: int = 1, headers: dict | None = None, **kw):
    url = f"https://s.com/a-guest-article-{n}/"
    return extract_article(url, html(**kw), "s.com", headers, listed=GuestSign.CATEGORY)


# --------------------------------------------------------------------------- ACC-05


@pytest.mark.parametrize(
    ("rel", "words"),
    [
        ("ugc,nofollow", ["nofollow", "ugc"]),
        ("nofollow,noopener", ["nofollow", "noopener"]),
        ("ugc, sponsored", ["sponsored", "ugc"]),
        ("NoFollow", ["nofollow"]),
        ("noopener;nofollow", ["nofollow", "noopener"]),
        (" , ", []),
    ],
)
def test_rel_with_commas(rel, words) -> None:
    link = article(body=f'<a rel="{rel}" href="https://p.com/">x</a>').links[0]
    assert link.rel == words and link.nofollow == bool(words)


# --------------------------------------------------------------------------- ACC-06


def test_bio_and_article_are_counted_apart() -> None:
    arts = [article(n, body=links(f"b{n}-", 3), bio=links(f"me{n}-", 1, "nofollow"))
            for n in range(3)]  # fmt: skip
    seen = observed_policy(arts, NOW)
    assert (seen.body.dofollow, seen.body.nofollow) == (9, 0)
    assert (seen.bio.dofollow, seen.bio.nofollow) == (0, 3)
    result = classify(SILENT, seen)
    assert result.label == FinalLabel.MIXED
    fields = result.as_policy_fields()
    assert (fields["bio_dofollow"], fields["bio_nofollow"]) == (0, 3)
    assert (fields["body_dofollow"], fields["body_nofollow"]) == (9, 0)


def test_many_article_links_do_not_hide_nofollow_bios() -> None:
    """12 of 14 followed would be "dofollow" if everything were added up."""
    arts = [article(n, body=links(f"b{n}-", 6), bio=links(f"me{n}-", 1, "nofollow"))
            for n in range(2)]  # fmt: skip
    assert classify(SILENT, observed_policy(arts, NOW)).label == FinalLabel.MIXED


def test_same_treatment_in_both_places() -> None:
    arts = [article(n, body=links(f"b{n}-", 2), bio=links(f"me{n}-", 1)) for n in range(3)]
    assert classify(SILENT, observed_policy(arts, NOW)).label == FinalLabel.DOFOLLOW


# --------------------------------------------------------------------------- ACC-07


def test_recent_articles_decide_if_there_are_enough() -> None:
    old = [article(n, body=links(f"o{n}-", 5), days_ago=900) for n in range(4)]
    new = [article(10 + n, body=links(f"n{n}-", 3, "nofollow"), days_ago=60) for n in range(2)]
    seen = observed_policy([*old, *new], NOW)
    assert (seen.dofollow, seen.nofollow, seen.articles) == (0, 6, 2)
    one_new = observed_policy([*old, new[0]], NOW)
    assert one_new.dofollow == 20  # one recent article is not enough to ignore the others


def test_old_evidence_is_kept_but_doubted() -> None:
    old = [article(n, body=links(f"o{n}-", 5), days_ago=900) for n in range(3)]
    result = classify(SILENT, observed_policy(old, NOW))
    assert result.label == FinalLabel.DOFOLLOW and result.needs_review
    assert result.weak == "no guest article from the last two years"
    undated = [article(n, body=links(f"o{n}-", 5), days_ago=None) for n in range(3)]
    assert classify(SILENT, observed_policy(undated, NOW)).weak is None  # unknown is not old


# --------------------------------------------------------------------------- ACC-08


def test_one_article_is_not_enough_to_be_sure() -> None:
    one = classify(SILENT, observed_policy([article(body=links("b", 12))], NOW))
    assert one.label == FinalLabel.DOFOLLOW and one.confidence == 0.5 and one.needs_review
    said = StatedResult(StatedPolicy.DOFOLLOW, "Links are dofollow.")
    assert classify(said, observed_policy([article(body=links("b", 12))], NOW)).needs_review
    empty = article(2)
    assert classify(
        SILENT, observed_policy([article(body=links("b", 12)), empty], NOW)
    ).needs_review
    two = [article(1, body=links("a", 6)), article(2, body=links("b", 6))]
    assert not classify(SILENT, observed_policy(two, NOW)).needs_review


def test_one_article_with_most_links_is_doubted() -> None:
    arts = [article(1, body=links("a", 18)), article(2, body=links("b", 1)),
            article(3, body=links("c", 1))]  # fmt: skip
    result = classify(SILENT, observed_policy(arts, NOW))
    assert result.weak == "most links are from one article" and result.confidence == 0.5


# --------------------------------------------------------------------------- ACC-09


@pytest.mark.parametrize(
    ("head", "headers", "noindex"),
    [
        ('<meta name="robots" content="noindex, follow">', {}, True),
        ('<meta name="robots" content="none">', {}, True),
        ("", {"x-robots-tag": "noindex"}, True),
        ("", {"x-robots-tag": "bingbot: noindex"}, False),
        ('<meta name="robots" content="index, follow">', {}, False),
    ],
)
def test_pages_hidden_from_search_engines_are_marked(head, headers, noindex) -> None:
    assert article(head=head, headers=headers).noindex is noindex


def test_links_through_the_site_itself_are_recorded_and_not_counted() -> None:
    data = article(
        body='<a href="/go/partner">Partner</a><a href="/out/?u=x">b</a>'
        '<a href="/redirect.php?id=3">c</a><a href="/leave?url=https%3A%2F%2Fp.com%2F">d</a>'
        '<a href="/go-karts/">not one</a><a href="/outdoor/tips/">nor this</a>',
    )
    assert [k.url.removeprefix("https://s.com") for k in data.links] == [
        "/go/partner", "/out/?u=x", "/redirect.php?id=3", "/leave?url=https%3A%2F%2Fp.com%2F",
    ]  # fmt: skip
    assert {k.zone for k in data.links} == {"redirect"} and data.links[0].anchor == "Partner"
    assert data.counts(BODY_ZONES) == (0, 0, 0) == data.domain_counts(BODY_ZONES)


# --------------------------------------------------------------------------- ACC-11


@pytest.mark.parametrize(
    ("header", "nofollow"),
    [
        ("bingbot: nofollow", False),
        ("bingbot: nofollow, noindex", False),
        ("bingbot: nofollow\nnoindex, nofollow", True),  # two headers
        ("googlebot: nofollow", True),
        ("bingbot: noindex, googlebot: nofollow", True),
        ("otherbot: none", False),
        ("max-snippet: 20, nofollow", True),
        ("unavailable_after: 25 Jun 2030 15:00:00 PST", False),
        ("NOFOLLOW", True),
    ],
)
def test_headers_for_other_crawlers_do_not_count(header, nofollow) -> None:
    assert article(headers={"x-robots-tag": header}).page_nofollow is nofollow


# -------------------------------------------------------------------- in a real crawl


class Site:
    """Twelve guest articles, the old ones first in the list; bios differ from the text."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.pages = {
            n: html(links(f"b{n}-", 3), links(f"me{n}-", 1, "nofollow"), days_ago=days)
            for n, days in enumerate([1500] * 6 + [40] * 6)
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(path)
        head = [("content-type", "text/html"), ("x-robots-tag", "bingbot: nofollow"),
                ("x-robots-tag", "noindex")]  # fmt: skip
        if path == "/":
            text = '<a href="/category/guest-posts/">Guest posts</a>'
        elif path == "/category/guest-posts/":
            text = "<main>" + "".join(
                f'<h2><a href="/our-guest-article-{n}/">A{n}</a></h2>' for n in self.pages
            ) + "</main>"  # fmt: skip
        elif path.startswith("/our-guest-article-"):
            text = self.pages[int(path.strip("/").rsplit("-", 1)[1])]
        else:
            return httpx.Response(404)
        return httpx.Response(200, headers=head, text=text)


class Browser:
    """Shows each page with nofollow added by a script."""

    def __init__(self, change: bool) -> None:
        self.change, self.asked = change, []

    async def render(self, url: str) -> str:
        self.asked.append(url)
        n = int(url.strip("/").rsplit("-", 1)[1])
        rel = "nofollow" if self.change else ""
        return html(links(f"b{n}-", 3, rel), links(f"me{n}-", 1, "nofollow"))


async def crawl(site: Site, renderer=None):
    return await crawl_domain(
        "s.com", CONFIG, "a@b.co", log_fetch=lambda *_: None, renderer=renderer,
        transport=httpx.MockTransport(site), limiter=DomainRateLimiter(0, 0),
    )  # fmt: skip


@pytest.fixture
def _june(monkeypatch):
    for module in ("prospector.crawler.pipeline", "prospector.classifier.observed"):
        monkeypatch.setattr(f"{module}.utcnow", lambda: NOW)


async def test_recent_articles_are_preferred_and_everything_is_stored(_june, engine) -> None:
    site = Site()
    result = await crawl(site)
    numbers = [int(p.final_url.strip("/").rsplit("-", 1)[1]) for p in result.articles]
    assert sum(n >= 6 for n in numbers) >= 3  # it went on past the old ones at the top
    assert numbers == sorted(numbers, key=lambda n: n < 6)

    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        site_id = Repos(s).websites.upsert("s.com", status="new")
    store_result(factory, site_id, result, extract_result(result))
    with session_scope(factory) as s:
        p = Repos(s).link_policies.get(site_id)
        assert p.final_label == "mixed" and p.newest_article == NOW - timedelta(days=40)
        assert p.bio_dofollow == 0 and p.bio_nofollow == p.guest_articles
        assert p.body_nofollow == 0 and p.body_dofollow == 3 * p.guest_articles
        assert "in the author box 0 of" in explain_label(p)
        assert all(a.noindex for a in Repos(s).sample_articles.for_site(site_id))
        assert all(a.dofollow_links for a in Repos(s).sample_articles.for_site(site_id))


# --------------------------------------------------------------------------- ACC-10


async def test_nofollow_added_by_a_script_is_noticed(_june) -> None:
    browser = Browser(change=True)
    result = await crawl(Site(), browser)
    assert len(browser.asked) == len([p for p in result.articles if p.rendered_js]) > 1
    assert extract_result(result).classification.label == FinalLabel.NOFOLLOW


async def test_one_comparison_is_enough_if_nothing_differs(_june) -> None:
    browser = Browser(change=False)
    result = await crawl(Site(), browser)
    assert len(browser.asked) == 1 and not any(p.rendered_js for p in result.articles)


def test_now_is_the_default() -> None:
    assert observed_policy([]).total == 0 and utcnow().tzinfo
