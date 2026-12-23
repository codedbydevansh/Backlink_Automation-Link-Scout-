"""Find the pages that matter on a site: write-for-us / guidelines, contact, about, terms,
guest-author listings, feeds, and article URLs (from listings, RSS/Atom and sitemaps)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from prospector.crawler.html import absolute_links, origin, safe_urljoin, soup_of
from prospector.domain_utils import is_same_site
from prospector.extractors.guest_signs import is_guest_name, listing_sign
from prospector.extractors.text import is_chrome, main_content

# role -> (url pattern, anchor-text pattern)
ROLE_PATTERNS: dict[str, tuple[re.Pattern, re.Pattern]] = {
    "guidelines": (
        re.compile(
            r"write-?for-?us|writeforus|guest-?(post|posting|blog|author|contribut)"
            r"|contribut(e|or|ors|ion)|submit-?(an-)?(article|post|guest)|submission"
            r"|become-?a-?(writer|contributor|author)|write-?with-?us|editorial-?guidelines",
            re.I,
        ),
        re.compile(
            r"write for us|guest post|guest blog|guest author|contribut|submit (an? )?"
            r"(article|post|guest)|submission guidelines|become a (writer|contributor|author)"
            r"|write with us|editorial guidelines",
            re.I,
        ),
    ),
    "contact": (
        re.compile(r"contact|get-in-touch|reach-us", re.I),
        re.compile(r"^\s*(contact|get in touch|reach us)", re.I),
    ),
    "about": (
        re.compile(r"about(-us|-me)?(/|$)|who-we-are|our-team|team(/|$)", re.I),
        re.compile(r"^\s*(about|who we are|our team)", re.I),
    ),
    "terms": (
        re.compile(r"terms|tos(/|$)|conditions|legal|terms-of-(use|service)", re.I),
        re.compile(r"terms|conditions|legal", re.I),
    ),
    "guest_listings": (
        re.compile(
            r"/(author|authors|contributor|contributors)/guest|/guest-?(author|post|posts|"
            r"contributor|contributors|blog)s?/?$|/(category|tag|topics?)/guest",
            re.I,
        ),
        re.compile(r"guest (posts?|authors?|contributors?)|contributors", re.I),
    ),
}

GUIDELINE_FALLBACK_PATHS = ("/write-for-us/", "/guest-post-guidelines/", "/contribute/")

_NOT_ARTICLE = re.compile(
    r"^/$|/wp-|/(category|categories|tag|tags|author|authors|page|search|feed|cart|checkout"
    r"|account|login|register|privacy(-policy)?|terms(-of-(use|service))?|terms-and-conditions"
    r"|contact(-us)?|about(-us)?|write-for-us|guest-post-guidelines|advertise|shop|products?"
    # what a company sells or runs, not what it writes
    r"|features?|services?|solutions?|platform|pricing|plans|widgets?|templates?|industr(y|ies)"
    r"|integrations?|courses?|events?|webinars?|careers?|jobs?|portfolio|case-stud(y|ies)"
    r"|partners?|docs|documentation|support|help|web-stories)"
    r"(/|$)",
    re.I,
)
_LISTING_PATH = re.compile(r"/(category|categories|tag|tags|topics?|author|authors)/", re.I)
_BLOG_PATH = re.compile(r"/(blog|news|articles?|insights|posts?|magazine|stories)/", re.I)
_DATE_PATH = re.compile(r"/20\d\d/(0?[1-9]|1[0-2])/")


@dataclass
class SiteLinks:
    guidelines: list[str] = field(default_factory=list)
    contact: list[str] = field(default_factory=list)
    about: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    guest_listings: list[str] = field(default_factory=list)
    feeds: list[str] = field(default_factory=list)
    articles: list[str] = field(default_factory=list)  # article-looking links on the page


def _score(role: str, url: str, text: str) -> int:
    url_pat, text_pat = ROLE_PATTERNS[role]
    path = urlsplit(url).path
    score = 0
    if url_pat.search(path):
        score += 2
    if text and text_pat.search(text):
        score += 3
    if score:
        score -= path.count("/") // 3  # prefer shallow pages
    return score


def names_guidelines(url: str) -> bool:
    """The address looks like a "write for us" page."""
    return _score("guidelines", url, "") > 0 and not _LISTING_PATH.search(urlsplit(url).path)


def find_site_links(html: str, base_url: str, domain: str) -> SiteLinks:
    soup = soup_of(html)
    links = [(u, t) for u, t in absolute_links(soup, base_url) if is_same_site(u, domain)]
    found = SiteLinks()
    for role in ROLE_PATTERNS:
        scored: dict[str, int] = {}
        for url, text in links:
            s = _score(role, url, text)
            if s > 0 and urlsplit(url).path not in ("", "/"):
                scored[url] = max(scored.get(url, 0), s)
        ranked = sorted(scored, key=lambda u: (-scored[u], len(u)))
        setattr(found, role, ranked)
    # a listing of guest posts (/category/guest-posts/) is not a guidelines page, and a
    # "guest post guidelines" page is not a listing of guest posts
    found.guidelines = [u for u in found.guidelines if not _LISTING_PATH.search(urlsplit(u).path)]
    found.guest_listings = [u for u in found.guest_listings if u not in found.guidelines[:1]]
    found.feeds = feed_links(soup, base_url)
    seen: set[str] = set()
    for url, _ in links:
        if url not in seen and looks_like_article(url, domain):
            seen.add(url)
            found.articles.append(url)
    return found


def feed_links(soup: BeautifulSoup, base_url: str) -> list[str]:
    out = []
    for link in soup.find_all("link", href=True):
        rel = " ".join(link.get("rel", [])).lower()
        typ = (link.get("type") or "").lower()
        if "alternate" in rel and ("rss" in typ or "atom" in typ):
            url = safe_urljoin(base_url, link["href"])
            if url and url not in out and "comments" not in url:
                out.append(url)
    return out


def looks_like_article(url: str, domain: str) -> bool:
    if not is_same_site(url, domain):
        return False
    parts = urlsplit(url)
    path = parts.path or "/"
    if _NOT_ARTICLE.search(path) or parts.query:
        return False
    slug = path.rstrip("/").rsplit("/", 1)[-1]
    return bool(_DATE_PATH.search(path)) or (slug.count("-") >= 2 and len(slug) >= 12)


def blog_first(urls: list[str]) -> list[str]:
    """Same order, but addresses that are clearly blog posts come first."""

    def is_blog(url: str) -> bool:
        path = urlsplit(url).path
        return bool(_BLOG_PATH.search(path) or _DATE_PATH.search(path))

    return sorted(urls, key=lambda u: not is_blog(u))


def listed_articles(html: str, base_url: str, domain: str) -> list[str]:
    """The articles a listing page is about, without those in its sidebar, menu or footer:
    "Recent posts" next to a list of guest posts are not guest posts."""
    root = main_content(soup_of(html))

    def own(tag) -> bool:
        return not any(is_chrome(t) for t in (tag, *tag.parents) if t is not root and t.name)

    def links(containers) -> list[str]:
        found = [u for c in containers if own(c) for u, _ in absolute_links(c, base_url)]
        return [u for u in dict.fromkeys(found) if looks_like_article(u, domain)]

    titles = root.find_all(["article", "h1", "h2", "h3", "h4"])
    return links(titles) or links(root.find_all(["li", "p", "div"], recursive=True))


def guest_pages(html: str, base_url: str, domain: str) -> list[str]:
    """Pages of guest authors or categories that a page links to (a list of contributors)."""
    urls = (u for u, _ in absolute_links(soup_of(html), base_url) if is_same_site(u, domain))
    return [u for u in dict.fromkeys(urls) if listing_sign(u)]


# --------------------------------------------------------------- feeds / sitemaps


@dataclass
class FeedItem:
    url: str
    title: str = ""
    published: datetime | None = None
    author: str = ""
    categories: list[str] = field(default_factory=list)

    @property
    def by_guest(self) -> bool:
        return is_guest_name(self.author) or any(
            listing_sign(f"https://x/category/{re.sub(r'[^a-z0-9]+', '-', c.lower())}/")
            for c in self.categories
        )


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def parse_feed(xml: str | bytes) -> list[FeedItem]:
    """RSS 2.0 or Atom items, newest first."""
    soup = BeautifulSoup(xml, "xml")
    items: list[FeedItem] = []
    for item in soup.find_all("item"):
        link = item.find("link")
        url = (link.get_text(strip=True) if link else "") or ""
        if not url:
            continue
        creator = item.find("creator") or item.find("author")
        items.append(
            FeedItem(
                url=url,
                title=(item.find("title").get_text(strip=True) if item.find("title") else ""),
                published=_parse_date(
                    item.find("pubDate").get_text() if item.find("pubDate") else None
                ),
                author=creator.get_text(strip=True) if creator else "",
                categories=[c.get_text(strip=True) for c in item.find_all("category")],
            )
        )
    for entry in soup.find_all("entry"):
        link = entry.find("link", rel="alternate") or entry.find("link")
        url = link.get("href", "") if link else ""
        if not url:
            continue
        name = entry.find("author")
        date = entry.find("published") or entry.find("updated")
        items.append(
            FeedItem(
                url=url,
                title=entry.find("title").get_text(strip=True) if entry.find("title") else "",
                published=_parse_date(date.get_text() if date else None),
                author=name.get_text(" ", strip=True) if name else "",
            )
        )
    epoch = datetime.min.replace(tzinfo=UTC)
    return sorted(items, key=lambda i: i.published or epoch, reverse=True)


@dataclass
class Sitemap:
    urls: list[tuple[str, datetime | None]] = field(default_factory=list)  # newest first
    children: list[str] = field(default_factory=list)  # from a sitemap index


def parse_sitemap(xml: str | bytes) -> Sitemap:
    soup = BeautifulSoup(xml, "xml")
    result = Sitemap()
    if soup.find("sitemapindex"):
        locs = [
            s.find("loc").get_text(strip=True) for s in soup.find_all("sitemap") if s.find("loc")
        ]

        # post sitemaps first: that is where articles live
        def is_posts(url: str) -> bool:
            return "post" in url.lower() or "blog" in url.lower()

        result.children = sorted(locs, key=lambda u: (not is_posts(u), u))
        return result
    for node in soup.find_all("url"):
        loc = node.find("loc")
        if not loc:
            continue
        lastmod = node.find("lastmod")
        result.urls.append(
            (loc.get_text(strip=True), _parse_date(lastmod.get_text() if lastmod else None))
        )
    epoch = datetime.min.replace(tzinfo=UTC)
    result.urls.sort(key=lambda p: p[1] or epoch, reverse=True)
    return result


def default_feed_url(base_url: str) -> str:
    return origin(base_url) + "/feed/"


def default_sitemap_url(base_url: str) -> str:
    return origin(base_url) + "/sitemap.xml"
