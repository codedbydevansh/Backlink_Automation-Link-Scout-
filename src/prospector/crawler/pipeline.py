"""Crawl one site: the RQ job's handler.

Order of work (stops early when the site must be skipped):
1. robots.txt + homepage (https, https://www., http);
2. terms page: skip the site if it clearly forbids scraping / automated access;
3. write-for-us / guidelines page (links, then a few common paths), contact, about;
4. 3-5 recent guest/contributor articles: guest-author or guest-post listings, then the
   RSS/Atom feed, then the sitemap, then article links on the homepage.

Outcome -> ``websites.status``: crawled / skipped (robots, terms, offsite redirect,
crawl-delay) / blocked (401/403/429 on the homepage) / failed (homepage gone).
Crawled sites then go through the extractors (site info, guidelines, contacts, sample
articles) and everything is stored in one transaction.
Network trouble raises :class:`TransientCrawlError` so the queue retries the site.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog

from prospector.classifier import classify_site
from prospector.config import AppConfig, ClassifierConfig, ConfigError
from prospector.crawler.fetcher import (
    FetchedPage,
    Fetcher,
    FetchError,
    FetchLog,
    PageBudgetExceededError,
    Renderer,
    RobotsDisallowedError,
    build_user_agent,
)
from prospector.crawler.html import origin, visible_text
from prospector.crawler.js_fallback import PlaywrightRenderer
from prospector.crawler.page_finder import (
    GUIDELINE_FALLBACK_PATHS,
    SiteLinks,
    article_links_from_listing,
    default_feed_url,
    default_sitemap_url,
    find_site_links,
    looks_like_article,
    parse_feed,
    parse_sitemap,
)
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.crawler.robots import RobotsUnavailableError
from prospector.crawler.terms import find_scraping_prohibition
from prospector.extractors.articles import BODY_ZONES
from prospector.extractors.site import SiteExtraction, extract_site
from prospector.extractors.summariser import Summariser, make_summariser
from prospector.storage.db import session_scope
from prospector.storage.models import SiteStatus, utcnow
from prospector.storage.repositories import Repos

log = structlog.get_logger(__name__)

BLOCKING_STATUSES = {401, 403, 429}


class TransientCrawlError(Exception):
    """Worth retrying later (network trouble, robots.txt unreachable...)."""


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

    def stop(self, status: SiteStatus, reason: str, evidence: str | None = None):
        self.status, self.reason, self.evidence = status, reason, evidence
        return self


class SiteCrawler:
    def __init__(self, domain: str, config: AppConfig, fetcher: Fetcher) -> None:
        self.domain = domain
        self.config = config
        self.f = fetcher

    async def crawl(self) -> SiteCrawlResult:
        res = SiteCrawlResult(self.domain)
        try:
            await self._crawl(res)
        except PageBudgetExceededError:
            res.budget_exhausted = True  # keep what we have
        res.pages_fetched = self.f.pages_fetched
        return res

    async def _crawl(self, res: SiteCrawlResult) -> None:
        home = await self._homepage(res)
        if home is None:
            return
        res.base_url = origin(home.final_url)

        delay = (await self.f.robots_policy(home.final_url)).crawl_delay(self.f.user_agent)
        if delay and delay > self.config.crawl.max_crawl_delay:
            res.stop(SiteStatus.SKIPPED, f"robots.txt Crawl-delay {delay:g}s is too long")
            return
        self.f.limiter.set_crawl_delay(self.domain, delay)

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
                raise TransientCrawlError(str(exc)) from None
            except FetchError as exc:
                last_error = exc.reason
                continue
            res.http_status = page.status
            if page.offsite_redirect:
                res.stop(
                    SiteStatus.SKIPPED,
                    f"homepage redirects to another site: {page.offsite_redirect}",
                )
                return None
            if page.status in BLOCKING_STATUSES:
                res.stop(SiteStatus.BLOCKED, f"homepage returned HTTP {page.status}")
                return None
            if page.status >= 500:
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
        for url in links.terms[:2]:
            page = await self._try(url, "terms")
            if page is None:
                continue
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
        guideline_urls = links.guidelines[:2] or [
            res.base_url + path for path in GUIDELINE_FALLBACK_PATHS
        ]
        for url in guideline_urls:
            page = await self._try(url, "guidelines")
            if page is not None:
                res.pages["guidelines"] = page
                break
        for role in ("contact", "about"):
            for url in getattr(links, role)[:1]:
                page = await self._try(url, role)
                if page is not None:
                    res.pages[role] = page

    # ------------------------------------------------------------ articles

    async def _articles(self, res: SiteCrawlResult, home: FetchedPage, links: SiteLinks) -> None:
        want = self.config.crawl.sample_articles
        candidates: list[str] = []
        source = None

        def add(urls, src: str) -> None:
            nonlocal source
            before = len(candidates)
            for u in urls:
                if u not in candidates and looks_like_article(u, self.domain):
                    candidates.append(u)
            if len(candidates) > before and source is None:
                source = src

        for url in links.guest_listings[:2]:
            if len(candidates) >= want:
                break
            page = await self._try(url, "listing")
            if page is not None:
                add(
                    article_links_from_listing(page.text, page.final_url, self.domain),
                    "guest-listing",
                )

        if len(candidates) < want:
            for url in (links.feeds or [default_feed_url(home.final_url)])[:1]:
                page = await self._try(url, "feed", html_only=False)
                if page is not None and page.is_xml:
                    add([item.url for item in parse_feed(page.content)], "feed")

        if len(candidates) < want:
            policy = await self.f.robots_policy(home.final_url)
            sitemap_urls = policy.sitemaps[:1] or [default_sitemap_url(home.final_url)]
            await self._from_sitemaps(sitemap_urls, add)

        if len(candidates) < want:
            add(links.articles, "homepage")

        res.article_source = source
        for url in candidates[: want * 2]:
            if len(res.articles) >= want:
                break
            page = await self._try(url, "article")
            if page is not None:
                res.articles.append(page)

    async def _from_sitemaps(self, urls: list[str], add: Callable) -> None:
        for url in urls:
            page = await self._try(url, "sitemap", html_only=False)
            if page is None or not page.is_xml:
                continue
            sitemap = parse_sitemap(page.content)
            if sitemap.children:
                for child in sitemap.children[:2]:
                    sub = await self._try(child, "sitemap", html_only=False)
                    if sub is not None and sub.is_xml:
                        add([u for u, _ in parse_sitemap(sub.content).urls], "sitemap")
                        break
            else:
                add([u for u, _ in sitemap.urls], "sitemap")

    # -------------------------------------------------------------- helper

    async def _try(self, url: str, stage: str, *, html_only: bool = True) -> FetchedPage | None:
        """Fetch a non-essential page; robots/HTTP/network problems just mean "not found"."""
        try:
            page = await self.f.fetch(url, stage, render_js=html_only)
        except (RobotsDisallowedError, FetchError, RobotsUnavailableError):
            return None
        if not page.ok or page.offsite_redirect:
            return None
        if html_only and not page.is_html:
            return None
        return page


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
    sleep=asyncio.sleep,
) -> SiteCrawlResult:
    ua = build_user_agent(contact_email)
    limiter = limiter or DomainRateLimiter(config.crawl.min_delay, config.crawl.max_delay)
    async with httpx.AsyncClient(transport=transport, http2=False) as client:
        fetcher = Fetcher(
            client,
            user_agent=ua,
            limiter=limiter,
            max_retries=config.crawl.max_retries,
            max_pages=config.crawl.max_pages_per_site,
            timeout=config.crawl.timeout,
            renderer=renderer,
            log=log_fetch,
            sleep=sleep,
        )
        return await SiteCrawler(domain, config, fetcher).crawl()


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
            _store_extraction(repos, website_id, extraction)


def _store_extraction(repos: Repos, website_id: int, ex: SiteExtraction) -> None:
    info = ex.info
    repos.websites.set_info(
        website_id, site_name=info.site_name, language=info.language, country=info.country
    )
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
    for contact in ex.contacts:
        repos.contacts.upsert(website_id, contact.type, contact.value, contact.source_url)
    for article in ex.articles:
        outbound, dofollow, nofollow = article.counts(BODY_ZONES)
        repos.sample_articles.upsert(
            website_id,
            article.url,
            title=article.title,
            published_at=article.published_at,
            outbound_links=outbound,
            dofollow_links=dofollow,
            nofollow_links=nofollow,
            links=[link.as_dict() for link in article.links],
        )
    repos.sample_articles.prune(website_id, [a.url for a in ex.articles])
    if (c := ex.classification) is not None:
        repos.link_policies.save_classification(website_id, **c.as_policy_fields())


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

    if not ctx.contact_email:
        raise ConfigError("USER_AGENT_CONTACT_EMAIL is not set; refusing to crawl.")
    with session_scope(ctx.session_factory) as s:
        site = Repos(s).websites.get(domain)
        if site is None:
            raise PermanentError(f"{domain} is not in the websites table")
        website_id = site.id

    renderer = None
    if ctx.config.crawl.js_fallback and PlaywrightRenderer.available():
        renderer = PlaywrightRenderer(build_user_agent(ctx.contact_email), ctx.config.crawl.timeout)

    db_log = _db_logger(ctx.session_factory, website_id, run_id)
    result = asyncio.run(
        crawl_domain(domain, ctx.config, ctx.contact_email, log_fetch=db_log, renderer=renderer)
    )
    extraction = extract_result(result, _summariser(ctx), ctx.config.classifier, db_log)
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
