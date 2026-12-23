"""Was this article written by a guest? Only then do its links say anything about what a guest
author gets: staff articles often link freely where guest articles do not.

Signs, strongest first. One is enough, and it is stored with the article:
- ``guest category``: listed under "Guest posts", or filed in such a category;
- ``contributor page``: linked from the page of a guest author or of the contributors;
- ``guest byline``: "Guest post by ...", an author called "Guest contributor";
- ``author bio``: a bio that links to the author's own site. A bio with only a social profile,
  or without any link, is what staff have too, so it is no sign.

The signs are looked for where they belong (byline, category, bio), not in the running text:
an article *about* guest posting is not a guest post.
"""

from __future__ import annotations

import re
from enum import StrEnum
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from prospector.extractors.text import json_ld, meta_content


class GuestSign(StrEnum):
    CATEGORY = "guest category"
    CONTRIBUTOR = "contributor page"
    BYLINE = "guest byline"
    BIO = "author bio"


_CATEGORY_PATH = re.compile(
    r"/(category|categories|tag|tags|topics?|section)/([^/]+/)*guest[-_]?(post|article|blog|author|"
    r"writer|contribut|column)?s?\w*/?$|/guest-?(posts?|articles?|blogs?|columns?)/?$",
    re.I,
)
_CONTRIBUTOR_PATH = re.compile(
    r"/(authors?|contributors?|writers?|profile|people)/([^/]*[-_])?(guest|contributors?)([-_][^/]*)?/?$"
    r"|/guest-?(authors?|contributors?|writers?|bloggers?)(/[^/]+)?/?$|/contributors?(/[^/]+)?/?$",
    re.I,
)
_CATEGORY_NAME = re.compile(
    r"^\W*(guest (posts?|articles?|blogs?|blogging|columns?|authors?|contributions?|contributors?|"
    r"writers?)|contributed( (posts?|articles?|content))?|contributor (posts?|articles?))\W*$",
    re.I,
)
_GUEST_NAME = re.compile(
    r"\b(guest|contributor|contributed|contributing (author|writer|editor))\b", re.I
)
# only at the start or the end of the article, where a site introduces a guest
_INTRO = re.compile(
    r"\b(guest (post|article|blog( post)?|contribution|column)\s*(is\s+)?"
    r"((was\s+)?(written|contributed)\s+)?(by|from|courtesy of)\b"
    r"|this (is a|is an?|post is a|article is a) guest (post|article|contribution|blog|column)\b"
    r"|(post|article|piece) (was |is |has been )?(contributed|submitted) by\b"
    r"|\b(is|was) (a |our )?guest (author|writer|contributor|blogger|columnist)\b"
    r"|about (the|our) guest (author|writer|contributor|blogger))",
    re.I,
)
_BYLINE_HINT = re.compile(
    r"(^|[-_\s])(byline|author|posted-by|meta-author|vcard|contributor)([-_\s]|$)", re.I
)
MAX_BYLINE = 200  # characters; more is a text block that happens to have such a class
EDGE = 400  # characters looked at, at the start and the end of the article


def listing_sign(url: str) -> GuestSign | None:
    """What a listing page at ``url`` says about the articles it lists."""
    path = urlsplit(url).path
    if _CATEGORY_PATH.search(path):
        return GuestSign.CATEGORY
    return GuestSign.CONTRIBUTOR if _CONTRIBUTOR_PATH.search(path) else None


def is_guest_name(name: str | None) -> bool:
    """An author or category name from a feed: "Guest Author", "Guest Posts"."""
    return bool(name) and len(name) <= 80 and bool(_GUEST_NAME.search(name))


def _filed_as_guest(soup: BeautifulSoup) -> bool:
    for a in soup.find_all("a", rel=True, href=True):
        rel = {r.lower() for r in (a["rel"] if isinstance(a["rel"], list) else a["rel"].split())}
        if rel & {"tag", "category"} and (
            _CATEGORY_NAME.match(a.get_text(" ", strip=True))
            or _CATEGORY_PATH.search(urlsplit(a["href"]).path)
        ):
            return True
    section = meta_content(soup, "article:section")
    return bool(section and _CATEGORY_NAME.match(section))


def _guest_byline(soup: BeautifulSoup, body: Tag | None) -> bool:
    if is_guest_name(meta_content(soup, "author", "article:author")):
        return True
    for obj in json_ld(soup):
        authors = obj.get("author")
        for author in authors if isinstance(authors, list) else [authors]:
            name = author.get("name") if isinstance(author, dict) else author
            if isinstance(name, str) and is_guest_name(name):
                return True
    for a in soup.find_all("a", rel=True, href=True):
        if "author" in str(a["rel"]).lower() and (
            is_guest_name(a.get_text(" ", strip=True)) or listing_sign(a["href"])
        ):
            return True
    root = body or soup
    for tag in root.find_all(["span", "div", "p", "a", "address", "small"], limit=2000):
        hints = " ".join([*(tag.get("class") or []), str(tag.get("id") or "")])
        if hints.strip() and _BYLINE_HINT.search(hints):
            text = tag.get_text(" ", strip=True)
            if len(text) <= MAX_BYLINE and _GUEST_NAME.search(text):
                return True
    text = " ".join(root.get_text(" ", strip=True).split())
    return bool(_INTRO.search(text[:EDGE]) or _INTRO.search(text[-EDGE:]))


def guest_sign(
    soup: BeautifulSoup, body: Tag | None, *, bio_links: int, listed: GuestSign | None = None
) -> GuestSign | None:
    """``listed``: the article was found on such a listing. ``bio_links``: links in the author
    bio to other sites, social networks not counted."""
    if listed is not None:
        return listed
    if _filed_as_guest(soup):
        return GuestSign.CATEGORY
    if _guest_byline(soup, body):
        return GuestSign.BYLINE
    return GuestSign.BIO if bio_links else None


def page_sign(url: str, html_title: str | None) -> GuestSign | None:
    """Like :func:`listing_sign`, but also believes a page that is called "Guest Posts"."""
    if sign := listing_sign(url):
        return sign
    return GuestSign.CATEGORY if html_title and _CATEGORY_NAME.match(html_title) else None
