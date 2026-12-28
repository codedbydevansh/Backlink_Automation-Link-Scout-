"""Crawl one site: the RQ job's handler.

Order of work (stops early when the site must be skipped):
1. robots.txt + homepage (https, https://www., http);
2. terms page: skip the site if it clearly forbids scraping / automated access;
3. write-for-us / guidelines page (links, then a few common paths), contact, about;
4. 3-5 recent guest articles: guest-post categories and contributor pages first, then the
   RSS/Atom feed, the sitemap and the homepage. An article counts only with a sign that a
   guest wrote it (``extractors/guest_signs.py``).

Outcome -> ``websites.status``: crawled / skipped (robots, terms, offsite redirect,
crawl-delay, HTTP 401/403, non-public address) / failed (homepage gone or broken).
Skipped sites are never retried automatically.
Crawled sites then go through the extractors (site info, guidelines, contacts, sample
articles) and everything is stored in one transaction.
Timeouts, network trouble, 429 and 5xx raise :class:`TransientCrawlError` so the queue
retries the site.
"""

from __future__ import annotations

import asyncio
import json
import re
import signal
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import structlog

from prospector.classifier import classify_site
from prospector.classifier.observed import RECENT
from prospector.config import AppConfig, ClassifierConfig, ConfigError, data_dir
from prospector.crawler.fetcher import (
    FetchedPage,
    Fetcher,
    FetchError,
    FetchLog,
    NonPublicAddressError,
    PageBudgetExceededError,
    Renderer,
    RobotsDisallowedError,
    build_user_agent,
)
from prospector.crawler.html import origin, soup_of, visible_text
from prospector.crawler.js_fallback import PlaywrightRenderer, looks_js_rendered
from prospector.crawler.netguard import guarded_transport
from prospector.crawler.page_finder import (
    GUIDELINE_FALLBACK_PATHS,
    SiteLinks,
    blog_first,
    default_feed_url,
    default_sitemap_url,
    find_site_links,
    guest_pages,
    listed_articles,
    looks_like_article,
    parse_feed,
    parse_sitemap,
)
from prospector.crawler.rate_limiter import DomainRateLimiter, RedisRateLimiter
from prospector.crawler.robots import RobotsUnavailableError
from prospector.crawler.terms import find_scraping_prohibition
from prospector.extractors.articles import BODY_ZONES, extract_article, published_date
from prospector.extractors.categories import categorise
from prospector.extractors.guest_page import is_invitation
from prospector.extractors.guest_signs import GuestSign, listing_sign, page_sign
from prospector.extractors.site import SiteExtraction, extract_site
from prospector.extractors.summariser import Summariser, make_summariser
from prospector.storage.db import session_scope
from prospector.storage.models import Contact, SiteStatus, utcnow
from prospector.storage.repositories import Repos

log = structlog.get_logger(__name__)

MAX_CONTACT_LENGTH = Contact.__table__.columns["value"].type.length
REFUSED_STATUSES = {401, 403}  # the site does not want us: never retried
CPU_SECONDS = 90  # per site; the slowest of 215 real sites needed 4
_TERMS_UNREAD = "terms of service could not be checked ({}): {}"
ENOUGH_GUESTS = 3  # guest articles; with these, no further source is searched
AUTHOR_SITEMAP = re.compile(r"author|contributor|categor", re.I)


class TransientCrawlError(Exception):
    """Worth retrying later (network trouble, robots.txt unreachable...).

    Raised instead of storing a result, so what we knew about the site stays as it is."""


@dataclass
class Miss:
    """Why there is no page."""

    reason: str
    temporary: bool = False  # "could not look", which is not "nothing there"
    gone: bool = False


class TooMuchWorkError(Exception):
    """A site's pages took far more computing time than any normal site needs."""


@contextmanager
def cpu_limit(seconds: float):
    """Stop code that computes for longer than ``seconds``. Waiting does not count, so slow
    websites are not affected. Linux only, where the workers run; does nothing elsewhere."""
    in_main = threading.current_thread() is threading.main_thread()
    if not hasattr(signal, "SIGVTALRM") or not in_main:
        yield
        return

    def stop(*_args) -> None:
        raise TooMuchWorkError(f"its pages needed more than {seconds:g} s of computing time")

    before = signal.signal(signal.SIGVTALRM, stop)
    signal.setitimer(signal.ITIMER_VIRTUAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)
        signal.signal(signal.SIGVTALRM, before)


@dataclass
class SiteCrawlResult:
    domain: str
    status: SiteStatus = SiteStatus.CRAWLED
    reason: str | None = None
    evidence: str | None = None
    http_status: int | None = None
    base_url: str | None = None
    pages: dict[str, FetchedPage] = field(default_factory=dict)
    articles: list[FetchedPage] = field(default_factory=list)
    article_source: str | None = None
    pages_fetched: int = 0
    budget_exhausted: bool = False
    contacts_unread: bool = False  # a contact page is there, but we could not read it

    def stop(self, status: SiteStatus, reason: str, evidence: str | None = None):
        self.status, self.reason, self.evidence = status, reason, evidence
        return self


class SiteCrawler:
    def __init__(
        self, domain: str, config: AppConfig, fetcher: Fetcher, found_url: str | None = None
    ) -> None:
        self.domain = domain
        self.found_url = found_url  # the page that a search or a seed list named
        self.config = config
        self.f = fetcher
        self.unanswered: dict[str, list[str]] = {}  # stage -> temporary problems
        self.contacts_unread = False

    async def crawl(self) -> SiteCrawlResult:
        res = SiteCrawlResult(self.domain)
        try:
            await self._crawl(res)
        except PageBudgetExceededError:
            res.budget_exhausted = True  # keep what we have
        res.pages_fetched = self.f.pages_fetched
        res.contacts_unread = self.contacts_unread
        return res

    async def _crawl(self, res: SiteCrawlResult) -> None:
        home = await self._homepage(res)
        if home is None:
            return
        res.base_url = origin(home.final_url)

        links = find_site_links(home.text, home.final_url, self.domain)
        if await self._terms_forbid(res, links):
            return
        await self._key_pages(res, links)
        await self._articles(res, home, links)

    # ------------------------------------------------------------- homepage

    async def _homepage(self, res: SiteCrawlResult) -> FetchedPage | None:
        last_error = "no response"
        for url in (
            f"https://{self.domain}/",
            f"https://www.{self.domain}/",
            f"http://{self.domain}/",
        ):
            try:
                page = await self.f.fetch(url, "homepage")
            except RobotsDisallowedError as exc:
                res.stop(SiteStatus.SKIPPED, str(exc))
                return None
            except RobotsUnavailableError as exc:
                if exc.no_connection:  # e.g. no HTTPS here: try the next address
                    last_error = str(exc)
                    continue
                raise TransientCrawlError(str(exc)) from None
            except NonPublicAddressError as exc:
                res.stop(SiteStatus.SKIPPED, exc.reason)
                return None
            except FetchError as exc:
                if not exc.temporary:
                    res.stop(SiteStatus.FAILED, f"homepage: {exc.reason}")
                    return None
                last_error = exc.reason
                continue
            res.http_status = page.status
            if page.offsite_redirect:
                res.stop(
                    SiteStatus.SKIPPED,
                    f"homepage redirects to another site: {page.offsite_redirect}",
                )
                return None
            if page.status in REFUSED_STATUSES:
                res.stop(SiteStatus.SKIPPED, f"homepage refused us (HTTP {page.status})")
                return None
            if page.status == 429 or page.status >= 500:
                raise TransientCrawlError(f"homepage returned HTTP {page.status}")
            if not page.ok:
                res.stop(SiteStatus.FAILED, f"homepage returned HTTP {page.status}")
                return None
            if not page.is_html:
                res.stop(SiteStatus.FAILED, f"homepage is not HTML ({page.content_type})")
                return None
            res.pages["home"] = page
            return page
        raise TransientCrawlError(f"homepage unreachable: {last_error}")

    # ---------------------------------------------------------------- terms

    async def _terms_forbid(self, res: SiteCrawlResult, links: SiteLinks) -> bool:
        """The site's terms forbid crawling, or it has terms and we cannot read them."""
        for url in links.terms[:2]:
            page = await self._get(url, "terms")
            if isinstance(page, Miss):
                if page.temporary:
                    raise TransientCrawlError(f"terms of service: {page.reason}")
                if page.gone:
                    continue
                res.stop(SiteStatus.SKIPPED, _TERMS_UNREAD.format(page.reason, url))
                return True
            if looks_js_rendered(page.text):
                res.stop(SiteStatus.SKIPPED, _TERMS_UNREAD.format("needs a browser", url))
                return True
            evidence = find_scraping_prohibition(visible_text(page.text))
            if evidence:
                res.pages["terms"] = page
                res.stop(
                    SiteStatus.SKIPPED,
                    f"terms of service forbid automated access ({url})",
                    evidence=evidence,
                )
                return True
            res.pages["terms"] = page
            return False
        return False

    # ----------------------------------------------------------- key pages

    async def _key_pages(self, res: SiteCrawlResult, links: SiteLinks) -> None:
        # the page a search found is the best guess, then the site's own links, then usual names
        known = [u for u in (self.found_url, *links.guidelines[:3]) if u]
        guesses = [res.base_url + path for path in GUIDELINE_FALLBACK_PATHS]
        for urls in (known, guesses):
            if await self._guidelines(res, urls):
                break
            if urls is known:  # guessed addresses may answer anything
                self._stop_if_unanswered("guidelines")
        for role in ("contact", "about"):
            for url in getattr(links, role)[:1]:
                page = await self._try(url, role)
                if page is not None:
                    res.pages[role] = page

    async def _guidelines(self, res: SiteCrawlResult, urls: list[str]) -> bool:
        seen: set[str] = set()
        for url in dict.fromkeys(urls):
            page = await self._try(url, "guidelines")
            if page is None or page.final_url in seen:
                continue
            seen.add(page.final_url)
            if is_invitation(page.final_url, page.text):
                res.pages["guidelines"] = page
                return True
        return False

    # ------------------------------------------------------------ articles

    async def _articles(self, res: SiteCrawlResult, home: FetchedPage, links: SiteLinks) -> None:
        """Guest articles first: only they show what a guest author gets. Then recent articles
        of any kind, because their page may still say that a guest wrote them."""
        want = self.config.crawl.sample_articles
        found: dict[str, GuestSign | None] = {}  # address -> why it is a guest article
        dates: dict[str, datetime] = {}  # where a feed tells
        now = utcnow()
        source: str | None = None

        def add(urls, src: str, sign: GuestSign | None = None) -> None:
            nonlocal source
            for u in urls:
                if looks_like_article(u, self.domain) and (u not in found or not found[u]):
                    found[u] = sign or found.get(u)
                    source = source or src

        def enough() -> bool:
            guests = sum(sign is not None for sign in found.values())
            return guests >= min(ENOUGH_GUESTS, want) and len(found) >= want

        listings = list(links.guest_listings)
        if (guide := res.pages.get("guidelines")) is not None:
            listings += guest_pages(guide.text, guide.final_url, self.domain)
        await self._guest_listings(listings, add, limit=3)

        if not enough():
            for url in (links.feeds or [default_feed_url(home.final_url)])[:1]:
                page = await self._try(url, "feed", html_only=False)
                if page is not None and page.is_xml:
                    items = parse_feed(page.content)
                    dates = {i.url: i.published for i in items if i.published}
                    add([i.url for i in items if i.by_guest], "feed", GuestSign.BYLINE)
                    add([i.url for i in items], "feed")

        if not enough():
            policy = await self.f.robots_policy(home.final_url)
            sitemap_urls = policy.sitemaps[:1] or [default_sitemap_url(home.final_url)]
            await self._from_sitemaps(sitemap_urls, add)

        if len(found) < want:
            add(blog_first(links.articles), "homepage")

        res.article_source = source
        if not found:
            self._stop_if_unanswered("listing", "feed", "sitemap")
        if not any(found.values()):
            self._stop_if_unanswered("listing")
        guests: list[FetchedPage] = []
        others: list[FetchedPage] = []
        old: list[FetchedPage] = []  # guest articles, but the policy may have changed since

        def is_old(url: str, published: datetime | None = None) -> bool:
            when = published or dates.get(url) or published_date(soup_of(""), url)
            return when is not None and now - when > RECENT

        # stable: guests before the rest, the last 12 months before older ones
        order = sorted(found, key=lambda u: (found[u] is None, is_old(u)))
        for url in order[: want * 2]:
            if len(guests) >= want or (
                len(guests) >= ENOUGH_GUESTS and len(guests) + len(others) >= want
            ):
                break
            try:
                page = await self._try(url, "article")
            except PageBudgetExceededError:
                res.budget_exhausted = True  # keep what we have
                break
            if page is None:
                if len(self.unanswered.get("article", [])) >= 3 and not guests + old + others:
                    break  # no point in asking a site that is down for ten more pages
                continue
            page.listed_as = found[url]
            data = extract_article(
                page.final_url, page.text, self.domain, page.headers, listed=page.listed_as
            )
            if not data.guest_sign:
                others.append(page)
            else:
                (old if is_old(url, data.published_at) else guests).append(page)
        guests = (guests + old)[:want]
        if len(self.unanswered.get("article", [])) > len(guests) + len(others):
            self._stop_if_unanswered("article")
        await self._as_browsers_see_them(guests)
        res.articles = guests + others[: max(0, want - len(guests))]

    async def _as_browsers_see_them(self, pages: list[FetchedPage]) -> None:
        """A script can add nofollow after loading. With a browser, one guest article is
        compared; only if its links differ, the next one is looked at too."""

        def links(page: FetchedPage) -> set[tuple[str, bool]]:
            data = extract_article(page.final_url, page.text, self.domain, page.headers)
            return {(lk.url, lk.nofollow) for lk in data.links if lk.zone in BODY_ZONES}

        for i, page in enumerate(pages):
            shown = await self.f.rendered(page, "article")
            if shown is page or links(shown) == links(page):
                return
            pages[i] = shown

    async def _guest_listings(self, urls: list[str], add: Callable, *, limit: int) -> None:
        """Lists of guest articles, and the pages of the contributors they lead to."""
        queue = list(dict.fromkeys(urls))
        for _ in range(limit):
            if not queue:
                return
            page = await self._try(queue.pop(0), "listing")
            if page is None:
                continue
            title = soup_of(page.text).find("h1")
            sign = page_sign(page.final_url, title.get_text(" ", strip=True) if title else None)
            listed = listed_articles(page.text, page.final_url, self.domain)
            add(listed, "guest-listing", sign)
            if not listed:
                queue += guest_pages(page.text, page.final_url, self.domain)[:limit]

    async def _from_sitemaps(self, urls: list[str], add: Callable) -> None:
        for url in urls:
            page = await self._try(url, "sitemap", html_only=False)
            if page is None or not page.is_xml:
                continue
            sitemap = parse_sitemap(page.content)
            if not sitemap.children:
                pages = [u for u, _ in sitemap.urls]
                await self._guest_listings([u for u in pages if listing_sign(u)], add, limit=2)
                add(blog_first(pages), "sitemap")
                continue
            # authors and categories have sitemaps of their own: the way to guest authors
            # that no menu links to
            for child in [c for c in sitemap.children if AUTHOR_SITEMAP.search(c)][:2]:
                sub = await self._try(child, "sitemap", html_only=False)
                if sub is not None and sub.is_xml:
                    pages = [u for u, _ in parse_sitemap(sub.content).urls if listing_sign(u)]
                    await self._guest_listings(pages, add, limit=2)
            for child in sitemap.children[:2]:
                sub = await self._try(child, "sitemap", html_only=False)
                if sub is not None and sub.is_xml:
                    add(blog_first([u for u, _ in parse_sitemap(sub.content).urls]), "sitemap")
                    break

    # -------------------------------------------------------------- helper

    async def _try(self, url: str, stage: str, *, html_only: bool = True) -> FetchedPage | None:
        """The page, or None. Temporary problems are remembered in ``unanswered``."""
        page = await self._get(url, stage, html_only=html_only)
        if isinstance(page, Miss):
            if stage in ("contact", "about") and not page.gone:
                self.contacts_unread = True
            if page.temporary:
                self.unanswered.setdefault(stage, []).append(page.reason)
            return None
        return page

    async def _get(self, url: str, stage: str, *, html_only: bool = True) -> FetchedPage | Miss:
        try:
            page = await self.f.fetch(url, stage, render_js=html_only)
        except RobotsDisallowedError as exc:
            return Miss(str(exc))
        except RobotsUnavailableError as exc:
            return Miss(str(exc), temporary=True)
        except FetchError as exc:
            return Miss(exc.reason, temporary=exc.temporary)
        if page.offsite_redirect:
            return Miss(f"redirects to another site: {page.offsite_redirect}")
        if not page.ok:
            return Miss(
                f"HTTP {page.status}",
                temporary=page.status == 429 or page.status >= 500,
                gone=page.status in (404, 410),
            )
        if html_only and not page.is_html:
            return Miss(f"is not HTML ({page.content_type})")
        return page

    def _stop_if_unanswered(self, *stages: str) -> None:
        for stage in stages:
            if reasons := self.unanswered.get(stage):
                raise TransientCrawlError(f"{stage} pages did not answer: {reasons[-1]}")


# ------------------------------------------------------------------- entry


async def crawl_domain(
    domain: str,
    config: AppConfig,
    contact_email: str,
    *,
    log_fetch: FetchLog,
    renderer: Renderer | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    limiter: DomainRateLimiter | None = None,
    max_pages: int | None = None,
    on_page: Callable[[str, FetchedPage], None] | None = None,
    before_page: Callable[[], None] | None = None,
    found_url: str | None = None,
    sleep=asyncio.sleep,
) -> SiteCrawlResult:
    ua = build_user_agent(contact_email)
    limiter = limiter or DomainRateLimiter(config.crawl.min_delay, config.crawl.max_delay)
    cap = config.crawl.max_pages_per_site
    transport = transport or guarded_transport()
    async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
        fetcher = Fetcher(
            client,
            user_agent=ua,
            limiter=limiter,
            max_retries=config.crawl.max_retries,
            max_pages=min(cap, max_pages) if max_pages else cap,
            max_crawl_delay=config.crawl.max_crawl_delay,
            timeout=config.crawl.timeout,
            renderer=renderer,
            on_page=on_page,
            before_page=before_page,
            log=log_fetch,
            sleep=sleep,
        )
        return await SiteCrawler(domain, config, fetcher, found_url).crawl()


@contextmanager
def logged_stage(log_fetch: FetchLog | None, stage: str, url: str | None = None):
    """Write one crawl_log row for a non-fetch stage: ok/error and how long it took."""
    started = time.monotonic()
    try:
        yield
    except Exception as exc:
        if log_fetch is not None:
            ms = int((time.monotonic() - started) * 1000)
            log_fetch(stage, url, "error", None, f"{type(exc).__name__}: {exc}"[:2000], ms)
        raise
    if log_fetch is not None:
        log_fetch(stage, url, "ok", None, None, int((time.monotonic() - started) * 1000))


def extract_result(
    result: SiteCrawlResult,
    summariser: Summariser | None = None,
    classifier_config: ClassifierConfig | None = None,
    log_fetch: FetchLog | None = None,
) -> SiteExtraction | None:
    """Extract and classify a successfully crawled site (skipped/blocked sites get none)."""
    if result.status != SiteStatus.CRAWLED or "home" not in result.pages:
        return None
    with logged_stage(log_fetch, "extract", result.base_url):
        extraction = extract_site(result.domain, result.pages, result.articles, summariser)
    with logged_stage(log_fetch, "classify", result.base_url):
        extraction.classification = classify_site(extraction, classifier_config)
    return extraction


def store_result(
    factory, website_id: int, result: SiteCrawlResult, extraction: SiteExtraction | None = None
) -> None:
    """Crawl outcome and everything extracted, in one transaction per site."""
    reason = result.reason
    if result.evidence:
        reason = f'{reason}: "{result.evidence}"'
    with session_scope(factory) as s:
        repos = Repos(s)
        repos.websites.set_status(
            website_id,
            result.status,
            skip_reason=reason,
            http_status=result.http_status,
            crawled_at=utcnow(),
        )
        if extraction is not None:
            _store_extraction(repos, website_id, extraction, partial=result.budget_exhausted)
            if not result.budget_exhausted:  # we looked everywhere: what is gone is gone
                if extraction.guidelines is None:
                    repos.guest_post_pages.prune(website_id, None)
                if not result.contacts_unread:
                    repos.contacts.prune(
                        website_id, [(c.type, c.value) for c in extraction.contacts]
                    )


def _knew_more(repos: Repos, website_id: int, ex: SiteExtraction) -> bool:
    """For a crawl that ran out of pages: does the label we have rest on better evidence? Then
    "we did not get that far" must not replace it."""
    old, new = repos.link_policies.get(website_id), ex.classification
    if old is None or new is None:
        return False
    if old.observed_ratio is not None and not old.guest_articles:
        return False  # from a version that did not ask whether a guest wrote the articles
    before = old.confidence if old.auto_confidence is None else old.auto_confidence
    return (before, old.guest_articles) > (new.confidence, new.observed.articles)


def _store_extraction(
    repos: Repos, website_id: int, ex: SiteExtraction, *, partial: bool = False
) -> None:
    info = ex.info
    repos.websites.set_info(
        website_id, site_name=info.site_name, language=info.language, country=info.country
    )
    category = categorise(
        name=info.site_name,
        topics=ex.guidelines.topics if ex.guidelines else (),
        titles=[a.title for a in ex.articles],
        summary=ex.guidelines.summary if ex.guidelines else None,
    )
    if category or not partial:  # a crawl that was cut short may only not have seen enough
        repos.websites.set_found_category(website_id, category)
    if (g := ex.guidelines) is not None:
        repos.guest_post_pages.upsert(
            website_id,
            g.url,
            guidelines_summary=g.summary,
            accepted_topics=g.topics or None,
            word_count_rule=g.word_count_rule,
            pricing=g.pricing.pricing,
            pricing_source_text=g.pricing.source_text,
            source_url=g.url,
        )
        repos.guest_post_pages.prune(website_id, g.url)
    for contact in ex.contacts:
        if len(contact.value) > MAX_CONTACT_LENGTH:
            continue  # a cut-off address or form URL would be wrong; better none
        repos.contacts.upsert(website_id, contact.type, contact.value, contact.source_url)
    # the sample articles and the label that rests on them: replaced together or not at all
    if partial and _knew_more(repos, website_id, ex):
        repos.link_policies.doubt(website_id, ex.classification.label)
        return
    for article in ex.articles:
        outbound, dofollow, nofollow = article.counts(BODY_ZONES)
        _, dofollow_domains, nofollow_domains = article.domain_counts(BODY_ZONES)
        repos.sample_articles.upsert(
            website_id,
            article.url,
            title=article.title,
            published_at=article.published_at,
            outbound_links=outbound,
            dofollow_links=dofollow,
            nofollow_links=nofollow,
            dofollow_domains=dofollow_domains,
            nofollow_domains=nofollow_domains,
            links=[link.as_dict() for link in article.links],
            guest_sign=article.guest_sign,
            noindex=article.noindex,
        )
    repos.sample_articles.prune(website_id, [a.url for a in ex.articles])
    if (c := ex.classification) is not None:
        fields = c.as_policy_fields()
        if partial:
            fields["weak_evidence"] = c.weak or "the page limit was reached before the end"
        repos.link_policies.save_classification(website_id, **fields)


def page_saver(folder: Path) -> Callable[[str, FetchedPage], None]:
    """Keep a copy of every fetched page plus an index, as evidence to check by hand."""

    def save(stage: str, page: FetchedPage) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        index = folder / "index.jsonl"
        number = len(index.read_text(encoding="utf-8").splitlines()) if index.exists() else 0
        name = f"{number + 1:02d}-{re.sub(r'[^a-z]+', '-', stage)}.html"
        (folder / name).write_bytes(page.content)
        keep = ("content-type", "x-robots-tag")
        headers = {k: v for k, v in page.headers.items() if k in keep}
        entry = {"file": name, "stage": stage, "url": page.final_url, "status": page.status}
        with index.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**entry, "headers": headers}) + "\n")

    return save


def _db_logger(factory, website_id: int, run_id: str) -> FetchLog:
    def _log(stage, url, status, http_status, error, duration_ms) -> None:
        with session_scope(factory) as s:
            Repos(s).crawl_log.add(
                stage=stage,
                status=status,
                website_id=website_id,
                run_id=run_id,
                url=url,
                http_status=http_status,
                error=error,
                duration_ms=duration_ms,
            )

    return _log


_summariser_cache: dict[tuple, Summariser] = {}


def _summariser(ctx: Any) -> Summariser:
    """One per worker process: Ollama if OLLAMA_URL answers, else key sentences."""
    cfg = ctx.config.extraction
    url = getattr(ctx, "ollama_url", None)
    key = (url, cfg.ollama_model, cfg.summary_sentences, cfg.ollama_timeout)
    if key not in _summariser_cache:
        _summariser_cache[key] = make_summariser(
            url,
            cfg.ollama_model,
            max_sentences=cfg.summary_sentences,
            timeout=cfg.ollama_timeout,
        )
    return _summariser_cache[key]


def crawl_site(domain: str, run_id: str, ctx: Any) -> str:
    """RQ handler: crawl ``domain`` and store the outcome."""
    from prospector.queue.jobs import PermanentError

    try:
        with cpu_limit(CPU_SECONDS):
            return _crawl_site(domain, run_id, ctx)
    except TooMuchWorkError as exc:
        raise PermanentError(f"{domain}: {exc}") from None


def _crawl_site(domain: str, run_id: str, ctx: Any) -> str:
    from prospector.queue.checkpoint import RunRepo
    from prospector.queue.jobs import LockLostError, PermanentError
    from prospector.queue.run_state import stop_check

    if not ctx.contact_email:
        raise ConfigError("USER_AGENT_CONTACT_EMAIL is not set; refusing to crawl.")
    with session_scope(ctx.session_factory) as s:
        site = Repos(s).websites.get(domain)
        if site is None:
            raise PermanentError(f"{domain} is not in the websites table")
        website_id, found_url = site.id, site.found_url
        run = RunRepo(s).get(run_id)
        max_pages = run.max_pages if run is not None else None
        save_pages = run is not None and run.save_pages

    delays = (ctx.config.crawl.min_delay, ctx.config.crawl.max_delay)
    limiter = RedisRateLimiter(ctx.redis, *delays) if ctx.redis is not None else None
    renderer = None
    if ctx.config.crawl.js_fallback and PlaywrightRenderer.available():
        renderer = PlaywrightRenderer(build_user_agent(ctx.contact_email), ctx.config.crawl.timeout)

    stopped = stop_check(ctx.session_factory, run_id)

    def before_page() -> None:
        stopped()
        still_ours()

    def still_ours() -> None:
        if ctx.lock is not None and ctx.lock.lost:
            raise LockLostError(f"{domain}: lost the lock, another worker may have it")

    db_log = _db_logger(ctx.session_factory, website_id, run_id)
    result = asyncio.run(
        crawl_domain(
            domain,
            ctx.config,
            ctx.contact_email,
            log_fetch=db_log,
            renderer=renderer,
            limiter=limiter,
            max_pages=max_pages,
            on_page=page_saver(data_dir() / "pages" / run_id / domain) if save_pages else None,
            before_page=before_page,
            found_url=found_url,
        )
    )
    extraction = extract_result(result, _summariser(ctx), ctx.config.classifier, db_log)
    still_ours()
    with logged_stage(db_log, "store", result.base_url):
        store_result(ctx.session_factory, website_id, result, extraction)
    log.info(
        "site.crawled",
        status=result.status.value,
        reason=result.reason,
        pages=result.pages_fetched,
        articles=len(result.articles),
        contacts=len(extraction.contacts) if extraction else 0,
        guidelines=bool(extraction and extraction.guidelines),
        label=extraction.classification.label.value if extraction else None,
    )
    return f"{result.status.value}: {result.reason or 'ok'}"
