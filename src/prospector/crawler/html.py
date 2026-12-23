"""HTML helpers shared by the crawler and the extractors."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

MAX_URL_LENGTH = 2000  # longer ones are junk, and too long for the database's unique index
NON_CONTENT_TAGS = ("script", "style", "noscript", "template", "svg", "iframe")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")
_SKIP_EXT = re.compile(
    r"\.(pdf|jpe?g|png|gif|webp|svg|zip|rar|gz|mp3|mp4|mov|avi|docx?|xlsx?|pptx?|css|js|ico)$",
    re.I,
)


def safe_urljoin(base: str, href: str) -> str:
    """``urljoin``, or "" for a malformed link such as ``https://[your-site]/``."""
    try:
        url = urljoin(base, href.strip())
        urlsplit(url)
    except ValueError:
        return ""
    return url


# Tags that never close by themselves, so open ones really are levels of nesting.
_LEVEL = re.compile(
    r"<(/?)(div|span|section|article|main|a|b|i|u|em|strong|font|big|small|ul|ol|table|"
    r"blockquote|center|code|sub|sup)\b",
    re.I,
)
MAX_DEPTH = 300  # real pages stay below 100; reading time grows with the square of the depth


def _cut_absurd_depth(html: str) -> str:
    depth = 0
    for tag in _LEVEL.finditer(html):
        depth = max(0, depth - 1) if tag.group(1) else depth + 1
        if depth > MAX_DEPTH:
            return html[: tag.start()]
    return html


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(_cut_absurd_depth(html or ""), "lxml")


def visible_text(html: str | BeautifulSoup) -> str:
    """Text a reader would see: no scripts/styles, one block per line."""
    soup = soup_of(html) if isinstance(html, str) else html
    for tag in soup(NON_CONTENT_TAGS):
        tag.decompose()
    lines = (line.strip() for line in soup.get_text("\n").splitlines())
    return "\n".join(" ".join(line.split()) for line in lines if line)


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s and s.strip()]


def absolute_links(html: str | BeautifulSoup, base_url: str) -> list[tuple[str, str]]:
    """(absolute_url, anchor_text) for every followable <a href>, fragment removed."""
    soup = soup_of(html) if isinstance(html, str) else html
    base_tag = soup.find("base", href=True)
    base = safe_urljoin(base_url, base_tag["href"]) or base_url if base_tag else base_url
    out: list[tuple[str, str]] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        url = safe_urljoin(base, href).split("#", 1)[0]
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or _SKIP_EXT.search(parts.path):
            continue
        if len(url) > MAX_URL_LENGTH:
            continue
        out.append((url, " ".join(a.get_text(" ").split())))
    return out


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"
