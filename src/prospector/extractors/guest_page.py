"""Is this page the site's own invitation to guest authors?

Many pages talk about guest posting: articles that explain it, agencies that sell it, lists of
other sites that accept it, lists of people who contributed to a program. Their words must not
become a site's policy. An invitation speaks for the site ("we welcome...", "send us...") and
tells the reader what to do. Each sign for or against is worth some points.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from prospector.crawler.html import soup_of
from prospector.extractors.text import clean_text, json_ld, ld_types

NEEDED = 3

_PIECE = (
    r"(guest )?(posts?|articles?|blogs?|blog posts?|drafts?|stor(y|ies)|content|contributions?)"
)
_WRITER = r"(guest )?(writers?|authors?|bloggers?|contributors?|columnists?|experts?)"
# what the page is, from its address or its heading
_NAMED_SO = re.compile(
    rf"\b(write|blog|publish) (for|with) (us|me|our)\b|\bguest (post|blog|author|article|writer|"
    rf"contributor|submission|contribution)s?( \w+)? (guidelines|submissions?|rules|policy|"
    rf"program)\b|"
    rf"\bsubmit (a |an |your )?{_PIECE}|\b(submission|contributor|contribution|writer|author|"
    rf"editorial) guidelines\b|\bbecome an? {_WRITER}\b|\bcontribute( to| an?\b|$)|"
    r"\bwrite for \w+$|^(guest post(s|ing)?|contribute|contributors?|submissions?)$|"
    r"\baccept(s|ing)? guest (posts?|articles?|blogs?)\b",
    re.I,
)
# the site itself invites; every pattern is one kind of sign
_INVITES = [
    re.compile(p, re.I)
    for p in (
        rf"\b(we|we're|we are|{{site}})\b[^.!?]{{0,40}}\b(accept(ing|s)?|welcom(e|es|ing)|"
        rf"look(ing)? for|open to|invit(e|es|ing)|seek(ing|s)?|publish(es|ing)?|love|encourage)\b"
        rf"[^.!?]{{0,60}}\b(guest|contribut\w+|submissions?|pitch(es)?|{_WRITER})\b",
        rf"\b(submit|send|e-?mail|pitch|share)( us| in)?( your| an?| the)( \w+){{0,2}} "
        rf"({_PIECE}|pitch(es)?|ideas?|topics?|proposals?|outlines?|titles?|submissions?)\b",
        r"\b(write|blog) for (us|our)\b|\bcontribute to (our|the|this) (\w+ )?"
        r"(blog|site|website|magazine|publication|journal|community)\b",
        rf"\bbecome (an?|our)( \w+)? {_WRITER}\b|\b(want|like|interested|wish)( \w+)? "
        rf"(to|in) (writ|contribut|submit|publish|guest|blog)\w*",
        r"\b(your|the|all|each|every|guest|submitted) (guest )?(posts?|articles?|submissions?|"
        r"drafts?|content|pieces?) (must|should|needs? to|has to|have to|will be|may not|cannot)\b",
    )
]
_INSTRUCTS = [
    re.compile(p, re.I)
    for p in (
        r"\b\d[\d,.]{2,}\s*(\+|(-|–|to|and) ?\d[\d,.]+)?\s*words\b",
        r"\b(original|unique|plagiari[sz]\w*|(not )?(been )?published elsewhere)\b",
        r"\b(author|short|brief|your) (bio|byline|biography)\b",
        r"\b(google docs?|word (doc|document|file)|\.docx?)\b",
        r"\b(review|respond|reply|get back)( to)?( \w+){0,4} within\b|\beditorial team\b",
        r"\b(topics|categories|subjects) (we|that|you|include|of interest)\b",
    )
]
_AGAINST: list[tuple[str, int, re.Pattern[str]]] = [
    (name, points, re.compile(pattern, re.I))
    for name, points, pattern in (
        (
            "sells links or posts",
            4,
            r"\b(guest post(ing)?|link[- ]building|blogger outreach|outreach|backlinks?) "
            r"(services?|packages?|agency|agencies|marketplace|provider|campaigns?|vendor)\b|"
            r"\b(buy|order|purchase) (\w+ )?(guest posts?|backlinks?|links|placements?)\b|"
            r"\badd to cart\b|\border now\b|\bmoney[- ]back\b|\bour clients\b|"
            r"\b(get|request) a (free )?(quote|proposal)\b|"
            r"\b(publish|place|secure) (your )?(\w+ )?(posts?|links?|articles?|content) on "
            r"(high|real|relevant|authority|top|premium|quality|\d+)",
        ),
        (
            "about other sites",
            4,
            r"\b(sites?|websites?|blogs?|publications?) (that|which|who) (accept|allow|take|"
            r"publish)s?\b|\blist of (\w+ ){0,3}(sites|websites|blogs)\b|"
            r"\b(guest (post(ing)?|blogging) (sites|websites|opportunities))\b",
        ),
        (
            "explains guest posting",
            3,
            r"\bguest (posting|blogging) (is|means|refers|involves|helps|can|works|has)\b|"
            r"\bwhat is (a )?guest (post|blog)|\bbenefits of guest\b|"
            r"\bguest (posting|blogging) (strategy|strategies|tips|guide|statistics|mistakes)\b",
        ),
        (
            "contributions to a program",
            4,
            r"\b(pull requests?|github|gitlab|open[- ]source|source code|commits?|merge requests?|"
            r"bug reports?|code of conduct|repositor(y|ies)|fork the)\b",
        ),
        ("asks for money", 4, r"\b(donat(e|es|ion|ions)|fundrais\w+|tax[- ]deductible)\b"),
        ("a job", 3, r"\b(full[- ]time|part[- ]time|salary|job description|cover letter|resume)\b"),
        ("search results", 5, r"\bsearch results?( for)?\b|\bresults for\b|\bnothing found\b"),
        (
            "not there",
            6,
            r"\b(page|article|post) (not found|doesn't exist|does not exist)\b|\berror 404\b|"
            r"\b404\b|\bdomain (is )?for sale\b",
        ),
        (
            "closed",
            6,
            r"\b(no longer|not( currently)?|don't|do not|stopped|aren't|paused)( \w+){0,2} "
            r"(accept|accepting|taking|publish|publishing)( \w+){0,3} "
            r"(guest|submissions|contributions|contributed)\b",
        ),
    )
]
_WRONG_PLACE = re.compile(
    r"/(services?|products?|shop|store|pricing|packages?|category|categories|tag|tags|author|"
    r"authors|search|cart|careers?|jobs?|docs?|documentation|wiki)(/|$)",
    re.I,
)
_ABOUT_IT = re.compile(  # a title that announces an article
    r"\b(how to|what (is|are)|why|when|ways|tips|guide to|best|top \d+|\d+\+? (\w+ ){0,3}"
    r"(sites|websites|blogs|ways|tips|reasons|examples)|vs\.?|examples?|benefits)\b",
    re.I,
)


def _words(url: str) -> str:
    return re.sub(r"[-_/+.]+", " ", urlsplit(url).path).strip()


def _headings(soup: BeautifulSoup) -> Iterable[str]:
    for tag in (soup.find("h1"), soup.title):
        if tag is not None:
            yield re.split(r"\s+[|–—-]\s+", tag.get_text(" ", strip=True))[0]


def invitation_score(url: str, html: str) -> tuple[int, list[str]]:
    """Points and the signs behind them. ``NEEDED`` points make an invitation."""
    soup = soup_of(html)
    text = " ".join(clean_text(html).split())
    headings = [h for h in _headings(soup) if h]
    score, signs = 0, []

    def add(points: int, sign: str) -> None:
        nonlocal score
        score += points
        signs.append(f"{points:+d} {sign}")

    announced = any(_ABOUT_IT.search(h) and not _INVITES[2].search(h) for h in headings)
    named = any(_NAMED_SO.search(h) for h in headings) or bool(_NAMED_SO.search(_words(url)))
    if named and not announced:
        add(3, "named like an invitation")
    invites = sum(bool(p.search(text)) for p in _INVITES)
    if invites:
        add(2 * min(invites, 3), "invites authors")
    if instructs := sum(bool(p.search(text)) for p in _INSTRUCTS):
        add(min(instructs, 3), "says what a post must look like")
    for name, points, pattern in _AGAINST:
        found = {m.group(0).lower() for m in pattern.finditer(text)}
        if found:
            add(-points if len(found) > 1 or points > 4 else -(points - 2), name)
        if any(pattern.search(h) for h in headings):
            add(-points, f"{name} (heading)")
    if _WRONG_PLACE.search(urlsplit(url).path):
        add(-3, "address of another kind of page")
    if announced:
        add(-3, "announces an article")
        if any(ld_types(o) & {"Article", "BlogPosting", "NewsArticle"} for o in json_ld(soup)):
            add(-1, "is an article")
    if not invites:
        add(-3, "invites nobody")
    return score, signs


def is_invitation(url: str, html: str) -> bool:
    return invitation_score(url, html)[0] >= NEEDED
