"""Stated link policy: what the guidelines page *says* about link attributes.

Looks for dofollow / do-follow / nofollow / no-follow / sponsored / ugc, handles negation
("we do not provide dofollow links" means nofollow; "we never nofollow" means dofollow)
and keeps the exact sentence as evidence.

Precedence, because pages often say several things ("one dofollow link in your bio;
other links are nofollow"):
1. a dofollow promise (or a negated nofollow) -> dofollow: the guest author gets one;
2. a nofollow statement (or a negated dofollow) -> nofollow;
3. rel="sponsored" / rel="ugc" as a link attribute -> sponsored / ugc.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from prospector.extractors.text import text_sentences, truncate
from prospector.storage.models import StatedPolicy

_DOFOLLOW = re.compile(r"\bdo[- ]?follow\b", re.I)
_NOFOLLOW = re.compile(r"\bno[- ]?follow\b", re.I)
# "do follow" / "no follow" with a space are ordinary English unless about links
_SPACED = re.compile(
    r"\b(do|no) follow\b(?!\s*(\(|\"|')?\s*(back)?links?\b|\s+attribute|\s+tag)", re.I
)
_SPONSORED_ATTR = re.compile(
    r"rel\s*=?\s*[\"']?\s*sponsored|\bsponsored\s+(attribute|tag|rel|links?)\b|"
    r"\b(marked|tagged|flagged|labell?ed)\s+(as\s+)?[\"']?sponsored",
    re.I,
)
_UGC_ATTR = re.compile(r"\bugc\b", re.I)

_NEGATION = re.compile(
    r"\b(no|not|never|don't|do not|doesn't|does not|won't|will not|can't|cannot|"
    r"can not|without|neither|nor|none)\b|n't\b",
    re.I,
)
_NEGATED_AFTER = re.compile(
    r"^\s*(back)?links?\s+(are|is|will be)\s+(not|never)\b|"
    r"^\s*(back)?links?\s+(aren't|isn't|won't be)\b|"
    r"^\s*(is|are)\s+(not|never)\s+(provided|allowed|given|offered|guaranteed|available)",
    re.I,
)
_WINDOW_WORDS = 6


@dataclass(frozen=True)
class StatedResult:
    policy: StatedPolicy
    evidence: str | None = None


def _negated(sentence: str, start: int, end: int) -> bool:
    """A negation within a few words before the keyword, or right after it."""
    before = sentence[:start].split()[-_WINDOW_WORDS:]
    if _NEGATION.search(" ".join(before)):
        return True
    return bool(_NEGATED_AFTER.match(sentence[end:]))


def _mentions(pattern: re.Pattern[str], sentence: str) -> list[bool]:
    """For each mention of ``pattern``: True if negated."""
    out = []
    for m in pattern.finditer(sentence):
        if " " in m.group(0) and _SPACED.match(sentence, m.start()):
            continue  # "do follow our rules"
        out.append(_negated(sentence, m.start(), m.end()))
    return out


def stated_policy(text: str | None) -> StatedResult:
    if not text:
        return StatedResult(StatedPolicy.NOT_MENTIONED)
    dofollow: str | None = None
    nofollow: str | None = None
    sponsored: str | None = None
    ugc: str | None = None
    for sentence in text_sentences(text):
        do = _mentions(_DOFOLLOW, sentence)
        no = _mentions(_NOFOLLOW, sentence)
        if dofollow is None and (any(not n for n in do) or any(no)):
            dofollow = sentence
        if nofollow is None and (any(do) or any(not n for n in no)):
            nofollow = sentence
        if sponsored is None and _SPONSORED_ATTR.search(sentence):
            sponsored = sentence
        if ugc is None and _UGC_ATTR.search(sentence):
            ugc = sentence
    for policy, evidence in (
        (StatedPolicy.DOFOLLOW, dofollow),
        (StatedPolicy.NOFOLLOW, nofollow),
        (StatedPolicy.SPONSORED, sponsored),
        (StatedPolicy.UGC, ugc),
    ):
        if evidence:
            return StatedResult(policy, truncate(evidence, 500))
    return StatedResult(StatedPolicy.NOT_MENTIONED)
