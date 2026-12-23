"""Sample articles: url, title, published date, and every outbound link with its rel.

Each link also records the page *zone* it sits in (body, bio, nav, header, footer,
sidebar, comments, social) so the link classifier (phase 6) can count only links in
the article body. Page-wide ``<meta name="robots" content="nofollow">`` and the
``X-Robots-Tag`` header are recorded too: they make every link nofollow.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import SplitResult, urlsplit

from bs4 import BeautifulSoup, Tag

from prospector.crawler.html import safe_urljoin, soup_of
from prospector.domain_utils import try_normalise_domain
from prospector.extractors.guest_signs import GuestSign, guest_sign
from prospector.extractors.text import (
    is_chrome,
    json_ld,
    largest_match,
    ld_types,
    meta_content,
)

NOFOLLOW_RELS = {"nofollow", "sponsored", "ugc"}
REDIRECT = "redirect"  # zone of links that go through the site itself: recorded, never counted
_REDIRECT_PATH = re.compile(
    r"/(go|goto|out|outbound|exit|recommends?|refer|redirect|away|jump)(/[^/]|/?$|\.php)", re.I
)
_REDIRECT_QUERY = re.compile(
    r"(^|&)(url|u|to|target|dest|destination|link|goto)=https?(:|%3a)", re.I
)
BODY_ZONES = {"body", "bio"}  # where a guest author's links live
MAX_LINKS = 300

_ARTICLE_SELECTORS = (
    "article",
    "[itemtype*='BlogPosting']",
    "[itemtype*='Article']",
    ".entry-content",
    ".post-content",
    ".article-content",
    ".article-body",
    ".post-body",
    "main",
    "[role=main]",
)
_ZONE_BY_TAG = {"nav": "nav", "header": "header", "footer": "footer", "aside": "sidebar"}
_ZONE_BY_ROLE = {
    "navigation": "nav",
    "banner": "header",
    "contentinfo": "footer",
    "complementary": "sidebar",
}


def _hint(words: str) -> re.Pattern[str]:
    """Match class/id tokens such as ``author-bio`` or ``site_footer``."""
    return re.compile(rf"(^|[-_\s])({words})([-_\s]|$)", re.I)


_ZONE_HINTS = [
    ("comments", _hint(r"comments?|comment-list|respond|disqus|replies")),
    ("social", _hint(r"share|sharing|social|sharedaddy|addtoany|sociable")),
    (
        "bio",
        _hint(
            r"author[-_]?(bio|box|info|description|card|about|profile|details|block)"
            r"|about[-_](the[-_])?author|byline-bio|bio|saboxplugin-wrap|abh_box"
        ),
    ),
    (
        "sidebar",
        _hint(r"sidebar|widget|widget-area|related|recommended|popular|newsletter|ads?|advert"),
    ),
    ("nav", _hint(r"nav|navbar|menu|breadcrumbs?|pagination|toc")),
    ("footer", _hint(r"footer|site-footer|colophon")),
    ("header", _hint(r"header|masthead|site-header|topbar")),
]
# parts of the header that have a value after their colon
_WITH_VALUE = re.compile(r"(unavailable_after|max-(snippet|image-preview|video-preview))$", re.I)
_SOCIAL_HOSTS = re.compile(
    r"(^|\.)(twitter\.com|x\.com|facebook\.com|linkedin\.com|instagram\.com|pinterest\.com|"
    r"reddit\.com|whatsapp\.com|t\.me|telegram\.me|tiktok\.com|threads\.net)$",
    re.I,
)
# "About the author" above a paragraph, for sites that do not mark the bio in their HTML
_BIO_HEADING = re.compile(
    r"^\W*(about (the |our )?(guest )?(author|writer|contributor|blogger)"
    r"|(guest )?(author|writer|contributor)(['’]?s)?( bio(graphy)?| info| profile)|bio)\W*$",
    re.I,
)
_BIO_START = re.compile(r"^\W*(about the (guest )?author|author bio|guest author)\b", re.I)
# "Jane Doe is a content writer at ..." as one of the last paragraphs
_AUTHOR_LINE = re.compile(
    r"^\W*(?:[A-Z][\w.'’-]+\s+){1,4}(?:is|works|writes|serves|leads|runs|has been)\b.{0,250}?\b"
    r"(?i:founder|co-?founder|ceo|cto|cmo|writer|blogger|author|market(?:er|ing)|editor|manager|"
    r"specialist|consultant|freelanc\w*|strategist|expert|developer|engineer|director|head|analyst|"
    r"enthusiast|professional|seo|content|student|coach|designer|owner)\b"
)
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_ROOT_TAGS = ("body", "html", "[document]")
_DATE_IN_URL = re.compile(r"/(20\d\d|19\d\d)/(0?[1-9]|1[0-2])(?:/(0?[1-9]|[12]\d|3[01]))?/")
_TITLE_SEP = re.compile(r"\s+[|–—·•»]\s+|\s+-\s+")


@dataclass(frozen=True)
class OutboundLink:
    url: str
    rel: list[str]
    anchor: str
    zone: str

    @property
    def nofollow(self) -> bool:
        return bool(NOFOLLOW_RELS & set(self.rel))

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class ArticleData:
    url: str
    title: str | None = None
    published_at: datetime | None = None
    links: list[OutboundLink] = field(default_factory=list)
    meta_nofollow: bool = False  # <meta name="robots" content="nofollow">
    header_nofollow: bool = False  # X-Robots-Tag: nofollow
    noindex: bool = False  # kept out of search engines: its links are worth little
    guest_sign: GuestSign | None = None  # why this counts as a guest article; None = it does not

    @property
    def page_nofollow(self) -> bool:
        return self.meta_nofollow or self.header_nofollow

    def counts(self, zones: set[str] | None = None) -> tuple[int, int, int]:
        """Raw (outbound, dofollow, nofollow): every link, page-level nofollow applied."""
        links = [lk for lk in self.links if zones is None or lk.zone in zones]
        dofollow = 0 if self.page_nofollow else sum(not lk.nofollow for lk in links)
        return len(links), dofollow, len(links) - dofollow

    def domain_counts(self, zones: set[str] | None = None) -> tuple[int, int, int]:
        """(domains, dofollow, nofollow): each external domain once per article.

        A domain linked several times is followed if any of its links is.
        """
        followed: dict[str, bool] = {}
        for lk in self.links:
            if zones is None or lk.zone in zones:
                domain = try_normalise_domain(lk.url) or lk.url
                followed[domain] = followed.get(domain, False) or not lk.nofollow
        total = len(followed)
        dofollow = 0 if self.page_nofollow else sum(followed.values())
        return total, dofollow, total - dofollow


# ---------------------------------------------------------------------- dates


def parse_date(value: str | None) -> datetime | None:
    """The date in UTC, or None. Pages hold dates that do not exist ("0000-00-00" is what some
    blog systems write for "none"): that is no date, and no reason to lose the page."""
    try:
        return _parse_date(value)
    except (ValueError, OverflowError):
        return None


def _parse_date(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
            if not m:
                return None
            dt = datetime(int(m[1]), int(m[2]), int(m[3]))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt = dt.astimezone(UTC)
    return dt if 1995 <= dt.year <= 2100 else None


def published_date(soup: BeautifulSoup, url: str) -> datetime | None:
    for candidate in (
        meta_content(soup, "article:published_time", "og:published_time"),
        meta_content(soup, "datePublished", "pubdate", "publish-date", "date", "dc.date"),
    ):
        if dt := parse_date(candidate):
            return dt
    for obj in json_ld(soup):
        is_article = ld_types(obj) & {"Article", "BlogPosting", "NewsArticle", "WebPage"}
        if is_article and (dt := parse_date(obj.get("datePublished"))):
            return dt
    tag = soup.find(attrs={"itemprop": "datePublished"})
    if tag and (dt := parse_date(tag.get("content") or tag.get("datetime"))):
        return dt
    for time in soup.find_all("time", attrs={"datetime": True}):
        if dt := parse_date(time["datetime"]):
            return dt
    if m := _DATE_IN_URL.search(urlsplit(url).path):
        return parse_date(f"{int(m[1]):04}-{int(m[2]):02}-{int(m[3] or 1):02}")
    return None


# ---------------------------------------------------------------------- title


def article_title(soup: BeautifulSoup, body: Tag | None) -> str | None:
    if body is not None and (h1 := body.find("h1")):
        text = h1.get_text(" ", strip=True)
        if text:
            return text[:500]
    if og := meta_content(soup, "og:title", "twitter:title"):
        return og[:500]
    if h1 := soup.find("h1"):
        text = h1.get_text(" ", strip=True)
        if text:
            return text[:500]
    if soup.title:
        title = soup.title.get_text(" ", strip=True)
        return (_TITLE_SEP.split(title)[0].strip() or title)[:500] if title else None
    return None


# ---------------------------------------------------------------------- links


def _hints(tag: Tag) -> str:
    classes = tag.get("class") or []
    if isinstance(classes, str):
        classes = [classes]
    return " ".join([*classes, tag.get("id") or ""])


def _bio_blocks(soup: BeautifulSoup, body: Tag | None) -> set[int]:
    """Author bios that only their heading or their wording gives away (ids of the tags)."""
    blocks: set[int] = set()
    for tag in soup.find_all([*_HEADINGS, "strong", "b", "p"]):
        text = tag.get_text(" ", strip=True)
        if len(text) > 60 or not _BIO_HEADING.match(text):
            continue
        if any(is_chrome(t) for t in tag.parents if t.name not in _ROOT_TAGS):
            continue  # the owner of the blog, in the sidebar
        start = tag if tag.name in _HEADINGS or tag.name == "p" else tag.parent
        for sibling in list(start.find_next_siblings(limit=3)):
            if sibling.name in _HEADINGS:
                break
            blocks.add(id(sibling))
    paragraphs = [p for p in (body or soup).find_all("p") if p.get_text(strip=True)]
    for p in paragraphs[-4:]:
        text = p.get_text(" ", strip=True)
        if _AUTHOR_LINE.match(text) or _BIO_START.match(text):
            blocks.add(id(p))
    return blocks


def link_zone(a: Tag, body: Tag | None, bios: frozenset[int] | set[int] = frozenset()) -> str:
    """Innermost recognisable zone of a link; "body" if inside the article body."""
    in_body = False
    for parent in a.parents:
        if parent is body:
            in_body = True
            break
        if not isinstance(parent, Tag) or parent.name in ("html", "[document]"):
            continue
        if id(parent) in bios:
            return "bio"
        if zone := _ZONE_BY_TAG.get(parent.name):
            return zone
        if zone := _ZONE_BY_ROLE.get((parent.get("role") or "").lower()):
            return zone
        hints = _hints(parent)
        if hints.strip():
            for zone, rx in _ZONE_HINTS:
                if rx.search(hints):
                    return zone
    return "body" if in_body else "other"


def _find_body(soup: BeautifulSoup) -> Tag | None:
    for selector in _ARTICLE_SELECTORS:
        found = largest_match(soup, selector)
        if found is not None and len(found.get_text(" ", strip=True)) >= 40:
            return found
    return _densest_text_block(soup)


MIN_BLOCK_CHARS = 400


def _densest_text_block(soup: BeautifulSoup) -> Tag | None:
    """For pages without <article>, <main> or a known class: the element whose own
    paragraphs hold the most text, outside menus, sidebars and comments."""
    totals: dict[int, tuple[int, Tag]] = {}
    for p in soup.find_all("p"):
        parent = p.parent
        if parent is None or parent.name in ("body", "blockquote", "li", "td"):
            continue
        size = totals.get(id(parent), (0, parent))[0] + len(p.get_text(" ", strip=True))
        totals[id(parent)] = (size, parent)
    for size, block in sorted(totals.values(), key=lambda t: -t[0]):
        if size < MIN_BLOCK_CHARS:
            return None
        if not any(is_chrome(t) for t in (block, *block.parents) if t.name not in _ROOT_TAGS):
            return block
    return None


def outbound_links(soup: BeautifulSoup, page_url: str, domain: str) -> list[OutboundLink]:
    """Every link to another registered domain, with rel and zone."""
    body = _find_body(soup)
    bios = _bio_blocks(soup, body)
    base_tag = soup.find("base", href=True)
    base = safe_urljoin(page_url, base_tag["href"]) or page_url if base_tag else page_url
    out: list[OutboundLink] = []
    redirects: list[OutboundLink] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        url = safe_urljoin(base, href).split("#", 1)[0]
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            continue
        target = try_normalise_domain(parts.netloc)
        if target is None:
            continue
        if target == domain:
            if (
                len(redirects) < MAX_LINKS
                and _is_redirect(parts)
                and (link_zone(a, body, bios) in BODY_ZONES)
            ):
                redirects.append(OutboundLink(url, [], _anchor(a), REDIRECT))
            continue
        rel = a.get("rel") or []
        words = rel if isinstance(rel, str) else " ".join(rel)
        rel = sorted({r.lower() for r in re.split(r"[\s,;]+", words) if r})  # also "ugc,nofollow"
        zone = link_zone(a, body, bios)
        if zone in BODY_ZONES and _SOCIAL_HOSTS.search(parts.netloc.lower().split(":")[0]):
            zone = "social"
        out.append(OutboundLink(url, rel, _anchor(a), zone))
        if len(out) >= MAX_LINKS:
            break
    return out + redirects


def _anchor(a: Tag) -> str:
    return " ".join(a.get_text(" ").split())[:200]


def _is_redirect(parts: SplitResult) -> bool:
    """A link of the site to itself that leads elsewhere: /go/partner, /out?url=https://..."""
    return bool(_REDIRECT_PATH.match(parts.path) or _REDIRECT_QUERY.search(parts.query))


def _robots_words(value: str | None) -> set[str]:
    return {t.lower() for t in re.split(r"[,\s]+", value or "") if t}


def _header_words(headers: dict[str, str]) -> set[str]:
    """X-Robots-Tag, as far as it speaks to everybody or to Google, the one that matters for
    backlinks. "bingbot: nofollow, noindex" is for Bing only, up to the end of that header."""
    words: set[str] = set()
    for name, value in headers.items():
        if name.lower() != "x-robots-tag":
            continue
        for line in value.splitlines():  # one line per header
            applies = True
            for part in line.split(","):
                first, colon, rest = part.partition(":")
                if colon and not _WITH_VALUE.match(first.strip()):
                    applies = first.strip().lower() in ("googlebot", "*", "robots")
                    part = rest
                if applies:
                    words |= _robots_words(part.partition(":")[0])
    return words


def extract_article(
    url: str,
    html: str,
    domain: str,
    headers: dict[str, str] | None = None,
    *,
    listed: GuestSign | None = None,
) -> ArticleData:
    """``listed``: the article was found on a list of guest posts or of a guest author."""
    soup = soup_of(html)
    body = _find_body(soup)
    metas = soup.find_all("meta", attrs={"name": re.compile(r"^(robots|googlebot)$", re.I)})
    meta = {word for m in metas for word in _robots_words(m.get("content"))}
    header = _header_words(headers or {})
    links = outbound_links(soup, url, domain)
    bio_links = sum(link.zone == "bio" for link in links)
    return ArticleData(
        url=url,
        title=article_title(soup, body),
        published_at=published_date(soup, url),
        links=links,
        guest_sign=guest_sign(soup, body, bio_links=bio_links, listed=listed),
        meta_nofollow=bool(meta & {"nofollow", "none"}),
        header_nofollow=bool(header & {"nofollow", "none"}),
        noindex=bool((meta | header) & {"noindex", "none"}),
    )
