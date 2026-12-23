"""Text helpers for the extractors: main content, clean text, JSON-LD, sentences."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from bs4 import BeautifulSoup, Tag

from prospector.crawler.html import NON_CONTENT_TAGS, sentences, soup_of

# Page chrome: never part of the content a reader came for.
CHROME_TAGS = ("nav", "header", "footer", "aside", "form")
CHROME_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search"}
_CHROME_HINT = re.compile(
    r"(^|[-_\s])(nav|navbar|menu|sidebar|widget|footer|header|breadcrumbs?|cookie|"
    r"share|sharing|social|related|newsletter|subscribe|comments?|respond)([-_\s]|$)",
    re.I,
)
_MAIN_SELECTORS = (
    "main",
    "[role=main]",
    "article",
    ".entry-content",
    ".post-content",
    ".article-content",
    ".page-content",
    "#content",
    ".content",
)


def _attr_text(tag: Tag) -> str:
    classes = tag.get("class") or []
    if isinstance(classes, str):
        classes = [classes]
    return " ".join([*classes, tag.get("id") or ""])


def is_chrome(tag: Tag) -> bool:
    """Navigation, header, footer, sidebar, share bar, comment section..."""
    if tag.name in CHROME_TAGS:
        return True
    if (tag.get("role") or "").lower() in CHROME_ROLES:
        return True
    return bool(_CHROME_HINT.search(_attr_text(tag)))


def _text_length(tag: Tag) -> int:
    return sum(len(s.strip()) for s in tag.find_all(string=True)
               if s.parent is not None and s.parent.name not in NON_CONTENT_TAGS)  # fmt: skip


def largest_match(root: Tag, selector: str) -> Tag | None:
    """The match with the most text: a page may use <article> for small cards too."""
    return max(root.select(selector), key=_text_length, default=None)


MIN_CONTENT_SHARE = 0.3  # of the page's text; less is a card or a teaser, not the content


def main_content(html: str | BeautifulSoup) -> Tag:
    """The element holding the page's main content (falls back to <body>)."""
    soup = soup_of(html) if isinstance(html, str) else html
    body = soup.body or soup
    enough = max(40, MIN_CONTENT_SHARE * _text_length(body))
    for selector in _MAIN_SELECTORS:
        found = largest_match(soup, selector)
        # <main> is the content by definition, however long the menus around it are
        needed = 40 if selector in ("main", "[role=main]") else enough
        if found is not None and _text_length(found) >= needed:
            return found
    return body


def clean_text(html: str | BeautifulSoup) -> str:
    """Readable main-content text: no scripts, menus, sidebars or footers."""
    soup = soup_of(html) if isinstance(html, str) else soup_of(str(html))
    root = main_content(soup)
    for tag in root.find_all(NON_CONTENT_TAGS):
        tag.decompose()
    for tag in [t for t in root.find_all(True) if t is not root and is_chrome(t)]:
        if not tag.decomposed:
            tag.decompose()
    lines = (line.strip() for line in root.get_text("\n").splitlines())
    return "\n".join(" ".join(line.split()) for line in lines if line)


def text_sentences(text: str) -> list[str]:
    """Sentences, also splitting list items and headings (one per line)."""
    return [s for s in sentences(text) if len(s) > 1]


def meta_content(soup: BeautifulSoup, *names: str) -> str | None:
    """content of the first <meta name=...> or <meta property=...> found, in order."""
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag and tag.get("content") and tag["content"].strip():
            return " ".join(tag["content"].split())
    return None


def json_ld(soup: BeautifulSoup) -> Iterator[dict[str, Any]]:
    """Every JSON-LD object on the page, flattening lists and @graph."""

    def walk(node: Any) -> Iterator[dict[str, Any]]:
        if isinstance(node, list):
            for item in node:
                yield from walk(item)
        elif isinstance(node, dict):
            yield node
            if "@graph" in node:
                yield from walk(node["@graph"])

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or script.get_text() or "")
            yield from walk(data)
        except (ValueError, TypeError, RecursionError):  # broken, or nested without an end
            continue


def ld_types(obj: dict[str, Any]) -> set[str]:
    kind = obj.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return {str(k) for k in kinds if k}


def truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
