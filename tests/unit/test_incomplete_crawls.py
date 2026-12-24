"""BUG-01 and SEC-07: "could not look" must never be stored as "there is nothing there"."""

from __future__ import annotations

import httpx
import pytest

from prospector.config import AppConfig
from prospector.crawler.pipeline import (
    TransientCrawlError,
    crawl_domain,
    extract_result,
    store_result,
)
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.outputs.causes import cause_of
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import SiteStatus
from prospector.storage.repositories import Repos
from prospector.storage.review import review_queue

HTML = {"content-type": "text/html"}
CONFIG = AppConfig(
    niches=["seo"],
    footprints=["write for us"],
    crawl={"min_delay": 0, "max_delay": 0, "max_retries": 0},
)
HOME = (
    '<a href="/terms/">Terms</a><a href="/write-for-us/">Write for us</a>'
    '<a href="/category/guest-posts/">Guest posts</a><p>' + "Welcome to our blog. " * 30 + "</p>"
)
LISTING = "<main>" + "".join(
    f'<h2><a href="/blog/how-we-grew-part-{n}/">Part {n}</a></h2>' for n in range(1, 7)
) + "</main>"  # fmt: skip
ARTICLE = "<article><h1>A</h1><p>" + "text " * 60 + "".join(
    f'<a href="https://p{{n}}{i}.com/">x</a> ' for i in range(4)
) + "</p></article>"  # fmt: skip


class Site:
    """A small healthy site. ``fail["/path"]``: status code, or "timeout"; prefixes count."""

    def __init__(self, **pages: str) -> None:
        self.fail: dict[str, int | str] = {}
        self.asked: list[str] = []
        self.home = HOME
        self.terms = "<p>" + "You may read and share our articles. " * 20 + "</p>"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(path)
        for prefix, problem in self.fail.items():
            if path.startswith(prefix):
                if problem == "timeout":
                    raise httpx.ReadTimeout("t")
                if problem == "offsite":
                    return httpx.Response(302, headers={"location": "https://other.com/terms/"})
                return httpx.Response(int(problem), headers=HTML, text="problem")
        pages = {
            "/": self.home,
            "/terms/": self.terms,
            "/write-for-us/": "<h1>Write for us</h1><p>We accept guest posts. Send your pitch.</p>",
            "/category/guest-posts/": LISTING,
        }
        if "/how-we-grew-part-" in path:
            return httpx.Response(200, headers=HTML, text=ARTICLE.replace("{n}", path[-2]))
        if path in pages:
            return httpx.Response(200, headers=HTML, text=pages[path])
        return httpx.Response(404, headers=HTML)

    async def crawl(self, max_pages: int | None = None):
        return await crawl_domain(
            "site.com", CONFIG, "a@b.co", log_fetch=lambda *_: None, max_pages=max_pages,
            transport=httpx.MockTransport(self), limiter=DomainRateLimiter(0, 0),
        )  # fmt: skip


@pytest.fixture
def site() -> Site:
    return Site()


# -------------------------------------------------------------------------- BUG-01


@pytest.mark.parametrize("problem", [503, 429, "timeout"])
async def test_article_pages_that_do_not_answer_are_tried_again_later(site, problem) -> None:
    site.fail["/blog/"] = problem
    with pytest.raises(TransientCrawlError, match="article"):
        await site.crawl()
    # it stops early: no point in asking a site that is down for ten more pages
    assert sum(p.startswith("/blog/") for p in site.asked) == 3


async def test_a_few_failing_articles_do_not_matter(site) -> None:
    site.fail = {"/blog/how-we-grew-part-1/": 503, "/blog/how-we-grew-part-3/": "timeout"}
    result = await site.crawl()
    assert result.status == SiteStatus.CRAWLED and len(result.articles) == 4


async def test_articles_that_are_gone_are_really_gone(site) -> None:
    site.fail["/blog/"] = 404
    result = await site.crawl()
    assert result.status == SiteStatus.CRAWLED and result.articles == []


async def test_guidelines_page_that_does_not_answer(site) -> None:
    site.fail["/write-for-us/"] = 502
    with pytest.raises(TransientCrawlError, match="guidelines"):
        await site.crawl()


async def test_an_outage_keeps_the_label_and_its_evidence(site, engine) -> None:
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        site_id = Repos(s).websites.upsert("site.com", status="new")

    def known():
        with session_scope(factory) as s:
            policy = Repos(s).link_policies.get(site_id)
            articles = Repos(s).sample_articles.for_site(site_id)
            return policy.final_label, policy.confidence, len(articles)

    result = await site.crawl()
    store_result(factory, site_id, result, extract_result(result))
    before = known()
    assert before == ("dofollow", 0.7, 5)
    site.fail["/blog/"] = 503
    with pytest.raises(TransientCrawlError):
        await site.crawl()  # nothing to store: the job is tried again
    assert known() == before


# -------------------------------------------------------------------------- SEC-07


@pytest.mark.parametrize("problem", [401, 403, 451, "offsite"])
async def test_terms_that_cannot_be_read_mean_no(site, problem) -> None:
    site.fail["/terms/"] = problem
    result = await site.crawl()
    assert result.status == SiteStatus.SKIPPED and "could not be checked" in result.reason
    assert cause_of(result.reason).key == "terms_unread"
    assert "/write-for-us/" not in site.asked


@pytest.mark.parametrize("problem", [500, 429, "timeout"])
async def test_terms_that_do_not_answer_now_are_asked_later(site, problem) -> None:
    site.fail["/terms/"] = problem
    with pytest.raises(TransientCrawlError, match="terms"):
        await site.crawl()


async def test_terms_blocked_by_robots_mean_no(site) -> None:
    allowed = site.__call__

    def with_robots(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /terms/")
        return allowed(request)

    result = await crawl_domain(
        "site.com", CONFIG, "a@b.co", log_fetch=lambda *_: None,
        transport=httpx.MockTransport(with_robots), limiter=DomainRateLimiter(0, 0),
    )  # fmt: skip
    assert result.status == SiteStatus.SKIPPED and "robots.txt" in result.reason


async def test_terms_that_only_a_browser_can_show_mean_no(site) -> None:
    site.terms = '<div id="root"></div><script src="a.js"></script>'
    result = await site.crawl()
    assert result.status == SiteStatus.SKIPPED and "could not be checked" in result.reason


@pytest.mark.parametrize("problem", [404, 410])
async def test_a_dead_link_to_the_terms_is_no_ban(site, problem) -> None:
    site.fail["/terms/"] = problem
    assert (await site.crawl()).status == SiteStatus.CRAWLED


# -------------------------------------------------------------------------- BUG-09


async def test_what_is_gone_from_a_site_goes_from_the_database(site, engine) -> None:
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        repos = Repos(s)
        site_id = repos.websites.upsert("site.com", status="new")
        repos.contacts.upsert(site_id, "email", "old@site.com", "https://site.com/contact/")
        repos.guest_post_pages.upsert(site_id, "https://site.com/blog/an-article/")

    async def crawl_and_store() -> tuple[int, int]:
        result = await site.crawl()
        store_result(factory, site_id, result, extract_result(result))
        with session_scope(factory) as s:
            repos = Repos(s)
            pages = [p.url for p in repos.guest_post_pages.for_site(site_id)]
            return [c.value for c in repos.contacts.for_site(site_id)], pages

    # the contact page is there but refuses us today: keep what we know
    site.home = HOME + '<a href="/contact/">Contact</a>'
    site.fail["/contact/"] = 403
    contacts, pages = await crawl_and_store()
    assert contacts == ["old@site.com"] and pages == ["https://site.com/write-for-us/"]
    # everything could be read, and it is not there any more
    site.fail = {"/write-for-us/": 404, "/contact/": 404}
    contacts, pages = await crawl_and_store()
    assert contacts == [] and pages == []


# ------------------------------------------------------------- the page limit (issue 8)


class Known:
    """The site in the database: crawl it with a page limit, then look at what is stored."""

    def __init__(self, site: Site, engine) -> None:
        self.site, self.factory = site, make_session_factory(engine)
        with session_scope(self.factory) as s:
            self.id = Repos(s).websites.upsert("site.com", status="new")

    async def crawl(self, max_pages: int | None = None):
        result = await self.site.crawl(max_pages)
        store_result(self.factory, self.id, result, extract_result(result))
        return result

    def policy(self):
        with session_scope(self.factory) as s:
            policy = Repos(s).link_policies.get(self.id)
            s.expunge(policy)
            return policy

    def stored(self) -> tuple[str, float, int]:
        with session_scope(self.factory) as s:
            articles = Repos(s).sample_articles.for_site(self.id)
        return self.policy().final_label, self.policy().confidence, len(articles)


@pytest.fixture
def known(site, engine) -> Known:
    return Known(site, engine)


@pytest.mark.parametrize("limit", [4, 5, 6, 7])
async def test_a_crawl_cut_off_by_the_page_limit_keeps_the_better_label(known, limit) -> None:
    await known.crawl()
    before = known.stored()
    assert before == ("dofollow", 0.7, 5)
    assert (await known.crawl(max_pages=limit)).budget_exhausted
    assert known.stored() == before
    assert known.policy().needs_review is False


async def test_a_cut_off_crawl_with_better_evidence_counts(known) -> None:
    await known.crawl(max_pages=5)
    assert known.stored() == ("dofollow", 0.5, 1)
    await known.crawl(max_pages=6)
    assert known.stored() == ("dofollow", 0.6, 2)
    await known.crawl()
    assert known.stored() == ("dofollow", 0.7, 5)


async def test_the_first_crawl_is_stored_and_says_that_it_is_partial(known) -> None:
    await known.crawl(max_pages=6)
    assert known.policy().weak_evidence == "the page limit was reached before the end"
    await known.crawl()  # the whole site: nothing partial any more
    assert known.policy().weak_evidence is None


async def test_a_complete_crawl_may_lower_the_label(known) -> None:
    await known.crawl()
    known.site.fail["/category/"] = 404  # the guest posts are really gone
    assert not (await known.crawl()).budget_exhausted
    assert known.stored() == ("unknown", 0.0, 0)


async def test_a_cut_off_crawl_that_contradicts_the_label_asks_a_person(known, monkeypatch) -> None:
    await known.crawl()
    nofollow = ARTICLE.replace("<a href", '<a rel="nofollow" href')
    monkeypatch.setitem(globals(), "ARTICLE", nofollow)
    await known.crawl(max_pages=6)
    assert known.stored() == ("dofollow", 0.7, 5)  # not everything was seen: no new label
    assert known.policy().needs_review is True
    assert known.policy().weak_evidence == "a later crawl, cut short, suggests nofollow"
    with session_scope(known.factory) as s:
        assert [i.why() for i in review_queue(s)] == [known.policy().weak_evidence]


async def test_the_review_page_names_the_real_reason(known) -> None:
    """The site says dofollow and so do its links: the doubt is something else."""
    await known.crawl(max_pages=5)
    with session_scope(known.factory) as s:
        Repos(s).link_policies.get(known.id).stated_policy = "dofollow"
        s.flush()
        assert [i.why() for i in review_queue(s)] == ["only one guest article"]


async def test_a_label_set_by_hand_survives_a_cut_off_crawl(known) -> None:
    await known.crawl()
    with session_scope(known.factory) as s:
        Repos(s).link_policies.apply_review(known.id, "dofollow", actor="Dev")
    await known.crawl(max_pages=4)
    assert known.stored() == ("dofollow", 1.0, 5)
    assert known.policy().manual_label == "dofollow" and not known.policy().needs_review


async def test_a_label_from_the_old_rules_is_not_protected(known) -> None:
    """Before guest articles were told apart, labels rested on any article at all."""
    await known.crawl()
    with session_scope(known.factory) as s:
        old = Repos(s).link_policies.get(known.id)
        old.confidence = old.auto_confidence = 0.9
        old.guest_articles = 0
    await known.crawl(max_pages=6)
    assert known.stored() == ("dofollow", 0.6, 2)
