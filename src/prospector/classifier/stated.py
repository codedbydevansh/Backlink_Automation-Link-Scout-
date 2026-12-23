"""Stated link policy: what the guidelines page *says* about the links of a guest author.

Looks for dofollow / do-follow / nofollow / no-follow / sponsored / ugc and keeps the exact
sentence as evidence. Each sentence is cut into clauses, and each mention in a clause is
either a promise, a refusal ("we stopped giving dofollow links" means nofollow; "we never
nofollow" means dofollow) or says nothing about guest links and is ignored:

- explanations: "A dofollow link passes authority";
- other people: "Many sites offer dofollow links";
- other links: "Sponsored posts are marked as sponsored", "Affiliate links are nofollow";
- wishes: "If you are only looking for a dofollow link, this is not for you";
- maybe: "We reserve the right to nofollow links".

Statements about the author bio and about the text of the article are kept apart. A general
statement holds for both. If bio and text differ, or the page contradicts itself, the policy is
``mixed``. rel="sponsored" / rel="ugc" count only if nothing else was said.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from prospector.extractors.text import text_sentences, truncate
from prospector.storage.models import StatedPolicy

_FOLLOW = re.compile(r"\b(?P<kind>do|no)(?P<gap>[- ]?)follow(ed|ing)?\b", re.I)
# "do follow" / "no follow" with a space are ordinary English unless about links
_ABOUT_LINKS = re.compile(r"\s*[\"'(]?\s*(back)?links?\b|\s+(attribute|tag)", re.I)
_SPONSORED_ATTR = re.compile(
    r"rel\s*=?\s*[\"']?\s*sponsored|\bsponsored\s+(attribute|tag|rel|links?)\b|"
    r"\b(marked|tagged|flagged|labell?ed)\s+(as\s+)?[\"']?sponsored",
    re.I,
)
_UGC_ATTR = re.compile(r"\bugc\b", re.I)

# ------------------------------------------------------------------------- refusals

_NEGATION = re.compile(
    r"\b(no|not(?!\s+only\b)|never|don't|do not|doesn't|does not|won't|will not|can't|cannot|"
    r"can not|without|neither|nor|none|stop(s|ped)?|ceased?|discontinued?|quit|"
    r"refus(e|es|ed|al)|refrain(ed)?|avoid|reject(s|ed)?|declined?|remove[sd]?|"
    r"hardly|rarely|seldom|instead of|rather than|used to|formerly|previously)\b|n't\b|"
    r"\b(was|were|had been)(\s+all)?$",
    re.I,
)
_REFUSED = (
    r"(rejected|ignored|declined|denied|refused|removed|deleted|prohibited|forbidden|banned|"
    r"disallowed|discontinued|unavailable|against|changed|converted|turned|switched)"
)
_NEGATED_AFTER = re.compile(
    r"^\s*(back)?links?\s+(are|is|will be)\s+(not|never|no longer)\b|"
    r"^\s*(back)?links?\s+(aren't|isn't|won't be)\b|"
    r"^\s*(is|are)\s+(not|never|no longer)\s+(provided|allowed|given|offered|guaranteed|available)|"
    r"^\s*((back)?links?\s+)?(cannot|can't|won't|(will|can|shall|may)\s+(not|never))\b|"
    r"^\s*((back)?links?(\s+allowed)?)?\s*[:=–—-]\s*(no|none|not|never)\b",
    re.I,
)
_REJECTED_AFTER = re.compile(
    rf"^\s*((back)?links?\s+|requests?\s+)*(is|are|get|gets|will be|will get|have been)\s+"
    rf"((all|always|strictly|automatically|immediately)\s+)?{_REFUSED}\b",
    re.I,
)
# "no more than one dofollow link", "you can't add more than 2 dofollow links": a limit,
# not a refusal
_LIMIT = re.compile(
    r"\b(no|not|never|can't|cannot|can not|don't|do not|won't|will not)\b[^.;,]{0,40}?"
    r"\b(more than|over|exceed(ing)?)\s+(a\s+|an\s+)?(one|two|three|four|five|single|\d+)\b",
    re.I,
)
# "Dofollow links are only for paying partners": a guest author without a budget gets none
_ONLY = re.compile(r"\b(only|exclusive(ly)?|reserved|restricted|limited to)\b", re.I)
_PAYING = re.compile(
    r"\b(pay(ing|s)?|paid|sponsor(s|ed)?|advertisers?|partners?|premium|clients?|customers?|fee)\b",
    re.I,
)

# "we change dofollow links to nofollow": what comes out counts. "We never change..." keeps it
_CHANGES = re.compile(
    r"\b(chang(e|es|ed|ing)|convert(s|ed|ing)?|turn(s|ed|ing)?|switch(es|ed|ing)?)\b", re.I
)
_INTO = re.compile(r"^\s*((back)?links?|attributes?|tags?)?\s*(in)?to\s*$", re.I)

# ------------------------------------------------- says nothing about a guest's links

# "Anyone charging you for a dofollow link...", "Many sites offer dofollow links": about
# others, unless the sentence also speaks for the site itself
_OTHERS = re.compile(
    r"\b(anyone|someone|google|search engines?|"
    r"(many|most|other|some) (web)?(sites|blogs|publishers|agencies|people))\b",
    re.I,
)
_OWN = re.compile(r"\b(we|our|us)\b", re.I)
_COMPARES = re.compile(r"\bdifferences? between\b|\b(vs\.?|versus)\s+(do|no)[- ]?follow\b", re.I)
_EXPLAINS = re.compile(
    r"\b(do|no)[- ]?follow[\"'”)]*\s*((back)?links?|attributes?|tags?)?[\"'”)]*\s*"
    r"((is|are)\s+(basically|simply|just|also)?\s*(an?|the|links?|those|ones|hyperlinks?|"
    r"regular|normal|when|how|what)\b|"
    r"(means?|refers?|tells?|pass(es)?|transfers?|helps?|signals?|instructs?|indicates?|"
    r"carr(y|ies)|allows?|does(n't| not)|do(n't| not))\b)",
    re.I,
)
# "sponsored posts", "all affiliate links", "links to other sites": not the guest's own
_SPECIAL = re.compile(
    r"\b((all|every|any|each|our|the)\s+){0,2}(sponsored|paid|affiliate|commercial|promotional|"
    r"advertis(ing|ement|er)|advertorial|comment|partner)s?\s+(guest\s+)?"
    r"(posts?|articles?|content|links?|placements?|reviews?|ads?|comments?|sections?)\b|"
    r"\b(other|additional|extra|further|remaining)\s+(\w+\s+)?(back)?links?\b|"
    r"\blinks?\s+to\s+(other|third[- ]party|affiliate|commercial)\b",
    re.I,
)
_GUEST = re.compile(
    r"\b(guests?|authors?|contributors?|writers?|bios?|bylines?)\b|"
    r"\byour (own )?(back)?(links?|site|website|article|post|content)\b|"
    r"\b(all|every|any|each|outbound|external|outgoing) (\w+ )?(back)?links?\b",
    re.I,
)
_WISH = re.compile(
    r"\b(look(ing)? for|after|wants?|wanted|wanting|needs?|needing|seek(s|ing)?|"
    r"ask(s|ing)? for|requests?( for)?|requesting|demand(s|ing)?|insist(s|ing)? on|"
    r"interested in|care about|in search of|in exchange for)\s+(\w+\s+){0,3}$",
    re.I,
)
_WE_GIVE = re.compile(
    r"\bwe\b.{0,20}\b(can|offer|provide|give|sell|charge|have|include|add)\b", re.I
)
_MAYBE = re.compile(
    r"\b(may|might|could)\s+(\w+\s+)?(be|become)\s+(\w+\s+){0,2}$|"
    r"\b(may|might|could)\s+(\w+\s+)?((add|apply|use|set)\s+(\w+\s+){0,2})?$|"
    r"\breserves? the right to\s+(\w+\s+){0,5}$",
    re.I,
)
_PERMITS = re.compile(r"\b(you|authors?|guests?|contributors?) (may|might|could)\b", re.I)

# --------------------------------------------------------------------------- where

_BIO = re.compile(
    r"\b(bios?|by-?lines?|biograph(y|ies)|(author|resource|about)[- ](box|section|profile|info|"
    r"credit|description|page)s?|about the author)\b",
    re.I,
)
_BODY = re.compile(
    r"\b(body|in-?text|in-?content|contextual|main (text|content)|"
    r"(in|within|inside) (the|your|an?) (\w+ )?(article|post|text|content|copy))\b",
    re.I,
)

# ------------------------------------------------------------------------- sentences

_CLAUSE = re.compile(
    r"\s*;\s*|,?\s+\b(?:but|while|whereas|however|although|though)\b\s*|"
    r",\s+(?:and\s+)?(?=(?:we|you|your|all|any|the|our|links?|one|it|they|other|additional|"
    r"body|bio|sponsored|paid|affiliate|do-?follow|no-?follow)\b)",
    re.I,
)
_JOINT = re.compile(r",|\band\b|&", re.I)
_SAME_BREATH = re.compile(r"^\s*(links?)?\s*(/|\(|or|nor)\s*$", re.I)  # "dofollow or do-follow"
_ANSWER = re.compile(r"^\W*(yes|no|nope|sorry|unfortunately)\b", re.I)
_OPENING = re.compile(r"^\W*(yes|no|nope|sorry|unfortunately)\s*[,.!:–—-]+\s*", re.I)
_WINDOW_WORDS = 6


@dataclass(frozen=True)
class StatedResult:
    policy: StatedPolicy
    evidence: str | None = None


def _mentions(clause: str) -> list[re.Match[str]]:
    return [
        m
        for m in _FOLLOW.finditer(clause)
        if m["gap"] != " " or _ABOUT_LINKS.match(clause, m.end())  # not "do follow our rules"
    ]


def _clauses(sentence: str) -> Iterator[str]:
    for part in _CLAUSE.split(_OPENING.sub("", sentence)):
        # "dofollow in the bio and nofollow in the text": one mention per clause
        start = 0
        found = _mentions(part)
        for one, two in zip(found, found[1:], strict=False):
            joints = list(_JOINT.finditer(part, one.end(), two.start()))
            if joints:
                yield part[start : joints[-1].start()]
                start = joints[-1].end()
        yield part[start:]


def _read(clause: str, sentence: str) -> list[bool]:
    """What the clause promises: True for each dofollow, False for each nofollow."""
    if _EXPLAINS.search(clause) and not _OWN.search(clause):
        return []
    if _SPECIAL.search(clause) and not _GUEST.search(_SPECIAL.sub(" ", clause)):
        return []
    out: list[bool] = []
    end, negated = 0, False
    mentions = _mentions(clause)
    if len(mentions) == 2 and _CHANGES.search(clause[: mentions[0].start()]):
        source, target = mentions
        if _INTO.match(clause[source.end() : target.start()]):
            kept = _NEGATION.search(clause[: source.start()])
            return [(source if kept else target)["kind"].lower() == "do"]
    for m in mentions:
        dofollow = m["kind"].lower() == "do"
        before, after = clause[end : m.start()], clause[m.end() :]
        joined = bool(end and _SAME_BREATH.match(before))
        window = " ".join(_LIMIT.sub(" ", before).split()[-_WINDOW_WORDS:])
        rejected = bool(_REJECTED_AFTER.match(after))
        negated = (negated and joined) or bool(
            _NEGATION.search(window) or _NEGATED_AFTER.match(after)
        )
        end = m.end()
        if rejected:
            if dofollow:
                out.append(False)
            continue
        if not negated:
            if _WISH.search(before) and not _WE_GIVE.search(sentence.partition(m.group(0))[2]):
                continue
            if _MAYBE.search(before) and not _PERMITS.search(before):
                continue
            if dofollow and _ONLY.search(clause) and _PAYING.search(clause):
                negated = True
        out.append(dofollow != negated)
    return out


def _statements(text: str) -> Iterator[tuple[str, str, bool]]:
    """(what to read, evidence, flip). A question states nothing unless the next sentence
    answers it: "Do you offer dofollow links? No." is a refusal, on its own it is a heading."""
    parts = text_sentences(text)
    for i, sentence in enumerate(parts):
        if (_OTHERS.search(sentence) or _COMPARES.search(sentence)) and not _OWN.search(sentence):
            continue
        if not sentence.rstrip("\"')").endswith("?"):
            yield sentence, sentence, False
            continue
        answer = parts[i + 1] if i + 1 < len(parts) else ""
        if (m := _ANSWER.match(answer)) and not _FOLLOW.search(answer):
            yield sentence, f"{sentence} {answer}", m.group(1).lower() != "yes"


def _combine(found: dict[tuple[str, bool], str], place: str) -> set[bool]:
    """What holds for ``place``: its own statements, else the general ones."""
    return {d for d in (True, False) if (place, d) in found} or {
        d for d in (True, False) if ("any", d) in found
    }


def stated_policy(text: str | None) -> StatedResult:
    if not text:
        return StatedResult(StatedPolicy.NOT_MENTIONED)
    found: dict[tuple[str, bool], str] = {}  # (place, dofollow) -> first sentence saying so
    sponsored: str | None = None
    ugc: str | None = None
    for sentence, evidence, flip in _statements(text):
        for clause in _clauses(sentence):
            bio, body = bool(_BIO.search(clause)), bool(_BODY.search(clause))
            place = "any" if bio == body else "bio" if bio else "body"
            for dofollow in _read(clause, sentence):
                found.setdefault((place, dofollow != flip), evidence)
        about_guests = not _SPECIAL.search(sentence) or _GUEST.search(_SPECIAL.sub(" ", sentence))
        if about_guests and not flip:
            if sponsored is None and _SPONSORED_ATTR.search(sentence):
                sponsored = evidence
            if ugc is None and _UGC_ATTR.search(sentence):
                ugc = evidence

    said = _combine(found, "bio") | _combine(found, "body")
    if said:
        policy = StatedPolicy.MIXED
        if len(said) == 1:
            policy = StatedPolicy.DOFOLLOW if True in said else StatedPolicy.NOFOLLOW
        sentences = dict.fromkeys(e for (_, d), e in found.items() if d in said)
        first = list(sentences)[: 2 if policy == StatedPolicy.MIXED else 1]
        return StatedResult(policy, truncate(" … ".join(first), 500))
    for policy, evidence in ((StatedPolicy.SPONSORED, sponsored), (StatedPolicy.UGC, ugc)):
        if evidence:
            return StatedResult(policy, truncate(evidence, 500))
    return StatedResult(StatedPolicy.NOT_MENTIONED)
