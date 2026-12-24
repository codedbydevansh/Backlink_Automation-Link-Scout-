"""Choose sites for the answer key and save their pages. Uses no search."""

from __future__ import annotations

import asyncio
import json
import random
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from prospector.accuracy.saved_web import NoWait, Recorder, SavedPages
from prospector.accuracy.store import Key
from prospector.config import AppConfig
from prospector.crawler.fetcher import (
    Fetcher,
    FetchError,
    PageBudgetExceededError,
    RobotsDisallowedError,
    build_user_agent,
)
from prospector.crawler.html import origin
from prospector.crawler.netguard import guarded_transport
from prospector.crawler.page_finder import (
    GUIDELINE_FALLBACK_PATHS,
    find_site_links,
    listed_articles,
    looks_like_article,
    names_guidelines,
)
from prospector.crawler.pipeline import SiteCrawlResult, crawl_domain
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.crawler.robots import RobotsUnavailableError
from prospector.outputs.causes import cause_of
from prospector.storage.models import FinalLabel, LinkPolicy, SiteStatus, Website

# shares of the sample by the label the workflow gave: rare labels get more than their share,
# or there would be nothing to learn about them
WANTED = {"dofollow": 0.4, "unknown": 0.3, "mixed": 0.15, "nofollow": 0.15}
LOW = 0.6
MAX_REQUESTS = 45  # per site, once; the crawler itself asks for up to 25 pages


@dataclass(frozen=True)
class Candidate:
    domain: str
    label: str
    niche: str
    low_confidence: bool


def candidates(s: Session) -> list[Candidate]:
    stmt = (
        select(Website.domain, Website.niche, LinkPolicy.auto_label, LinkPolicy.final_label,
               LinkPolicy.auto_confidence, LinkPolicy.confidence)
        .join(LinkPolicy, LinkPolicy.website_id == Website.id)
        .where(Website.status == SiteStatus.CRAWLED.value, Website.excluded.is_(False))
    )  # fmt: skip
    return [
        Candidate(domain, auto or final, niche or "", (auto_conf if auto else conf) < LOW)
        for domain, niche, auto, final, auto_conf, conf in s.execute(stmt)
    ]


def ranked(found: list[Candidate], total: int, seed: int) -> list[Candidate]:
    """Everybody, best mix first: the first ``total`` have the wanted labels, about half of
    each with low confidence (where there are any), and as many niches as possible. Who comes
    later stands in for sites that cannot be saved."""
    rng = random.Random(seed)
    groups: dict[str, list[Candidate]] = defaultdict(list)
    for c in sorted(found, key=lambda c: c.domain):
        groups[c.label].append(c)
    for label, group in groups.items():
        rng.shuffle(group)
        groups[label] = _alternate(group)
    first: list[Candidate] = []
    for label in FinalLabel:
        first += groups[label.value][: round(WANTED[label.value] * total)]
    rest = [c for group in groups.values() for c in group if c not in first]
    rng.shuffle(rest)  # also fills the share of a label that is too rare
    return first + rest


def _alternate(group: list[Candidate]) -> list[Candidate]:
    """Turn by turn through (confidence, niche), so that every prefix is a good mix."""
    piles: dict[tuple[bool, str], list[Candidate]] = defaultdict(list)
    for c in group:
        piles[c.low_confidence, c.niche].append(c)
    order = sorted(piles, key=lambda k: (k[1], k[0]))
    out: list[Candidate] = []
    while any(piles.values()):
        for low in (True, False):
            for key in order:
                if key[0] is low and piles[key]:
                    out.append(piles[key].pop())
                    order.remove(key)
                    order.append(key)
                    break
    return out


# ------------------------------------------------------------------------- saving


async def save_site(
    domain: str, key_folder, config: AppConfig, email: str, *,
    live: httpx.AsyncBaseTransport | None = None, limiter: DomainRateLimiter | None = None,
) -> str | None:  # fmt: skip
    """Crawl once and keep all answers. Returns why the site cannot be used, or None."""
    folder = key_folder / "pages" / domain
    pages = SavedPages(folder)
    crawl = config.crawl
    limiter = limiter or DomainRateLimiter(crawl.min_delay, crawl.max_delay)
    recorder = Recorder(pages, live or guarded_transport(), limiter, MAX_REQUESTS)
    try:
        result = await crawl_domain(
            domain, config, email, log_fetch=lambda *_: None, transport=recorder,
            limiter=NoWait(limiter),
        )  # fmt: skip
        if result.status != SiteStatus.CRAWLED:
            return f"{result.status.value}: {result.reason}"
        await _more_pages(domain, result, recorder, limiter, config, email)
    except Exception as exc:  # one site must not stop the others
        return f"{type(exc).__name__}: {exc}"
    listing = {"pages": _to_show(result, pages, domain)}
    (folder / "show.json").write_text(json.dumps(listing, indent=1), encoding="utf-8")
    return None


async def _more_pages(domain, result: SiteCrawlResult, recorder, limiter, config, email) -> None:
    """Pages that the crawler did not need today but a better one may ask for tomorrow."""
    home = result.pages["home"]
    links = find_site_links(home.text, home.final_url, domain)
    wanted = [
        *links.guidelines[:6],
        *links.guest_listings[:4],
        *links.contact[:2],
        *links.about[:1],
        *(origin(home.final_url) + path for path in GUIDELINE_FALLBACK_PATHS),
    ]
    async with httpx.AsyncClient(transport=recorder, trust_env=False) as client:
        fetcher = Fetcher(
            client, user_agent=build_user_agent(email), limiter=NoWait(limiter), max_retries=1,
            max_pages=MAX_REQUESTS, max_crawl_delay=config.crawl.max_crawl_delay,
            timeout=config.crawl.timeout,
        )  # fmt: skip
        for url in dict.fromkeys(wanted):
            try:
                page = await fetcher.fetch(url, "saved", render_js=False)
                if page.ok and url in links.guest_listings:
                    for article in listed_articles(page.text, page.final_url, domain)[:3]:
                        await fetcher.fetch(article, "saved", render_js=False)
            except PageBudgetExceededError:
                return
            except (FetchError, RobotsDisallowedError, RobotsUnavailableError):
                continue


def _to_show(result: SiteCrawlResult, pages: SavedPages, domain: str) -> dict[str, list[str]]:
    """Which saved pages a person gets to see. Nothing about what the workflow made of them."""
    good = [u for u, a in pages.index.items() if a.get("status") == 200 and _is_html(a)]
    read = [a.final_url for a in result.articles]
    articles = read + [u for u in good if looks_like_article(u, domain) and u not in read]
    guest = [u for u in good if names_guidelines(u)]
    if (page := result.pages.get("guidelines")) is not None and page.final_url not in guest:
        guest.append(page.final_url)
    return {
        "home": [result.pages["home"].final_url],
        "guest": sorted(guest),  # in no order that would give a hint
        "articles": [u for u in articles if u not in guest][:8],
    }


def _is_html(entry: dict) -> bool:
    kind = next((v for k, v in entry["headers"] if k == "content-type"), "text/html")
    return "html" in kind.lower()


async def save_sites(
    found: list[Candidate], key: Key, total: int, config: AppConfig, email: str,
    *, at_once: int = 20, say: Callable[[str], None] = print, save=save_site,
) -> list[str]:  # fmt: skip
    """Save sites in order until there are ``total``. Different sites at the same time, each
    one slowly."""
    waiting = iter(found)
    usable: list[str] = []
    asked = 0
    reasons: Counter[str] = Counter()  # why sites could not be used

    async def worker() -> None:
        nonlocal asked
        while len(usable) < total:
            candidate = next(waiting, None)
            if candidate is None:
                return
            asked += 1
            problem = await save(candidate.domain, key.folder, config, email)
            if problem is not None:
                reasons[cause_of(problem).label] += 1
            elif len(usable) < total:
                usable.append(candidate.domain)
            why = "; ".join(f"{n} x {reason}" for reason, n in reasons.most_common())
            say(
                f"{len(usable)} of {total} sites saved, {asked} tried"
                + (f" ({why})" if why else "")
            )

    await asyncio.gather(*(worker() for _ in range(min(at_once, total))))
    return usable
