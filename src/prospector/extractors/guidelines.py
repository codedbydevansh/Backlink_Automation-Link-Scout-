"""Write-for-us / guest post guidelines: summary, topics, word count, pricing."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import Tag

from prospector.crawler.html import soup_of
from prospector.extractors.guest_page import is_invitation
from prospector.extractors.summariser import KeySentenceSummariser, Summariser
from prospector.extractors.text import clean_text, main_content, text_sentences, truncate
from prospector.storage.models import Pricing

MAX_TOPICS = 25
MAX_TOPIC_CHARS = 60

# ------------------------------------------------------------------ word count

_NUM = r"(\d{1,2}(?:[,.\s]\d{3})|\d{2,5})"
_MIN_WORDS = re.compile(
    rf"(at least|minimum(?: of)?|min\.?|no (?:less|fewer) than|not less than|"
    rf"(?<!no )(?<!not )more than|(?<!no )(?<!not )over|"
    rf"longer than|upwards of)\s+(?:a\s+)?{_NUM}\s*\+?\s*words",
    re.I,
)
_MAX_WORDS = re.compile(
    rf"(up to|maximum(?: of)?|max\.?|no more than|not more than|not exceed(?:ing)?|"
    rf"under|less than|fewer than|at most|shorter than)\s+(?:a\s+)?{_NUM}\s*words",
    re.I,
)
_RANGE_WORDS = re.compile(rf"(?:between\s+)?{_NUM}\s*(?:-|–|—|to|and)\s*{_NUM}\s*words", re.I)
_PLUS_WORDS = re.compile(
    rf"{_NUM}\s*\+\s*words|{_NUM}\s*words?\s*(?:or more|and above|\+|min)", re.I
)
_BARE_WORDS = re.compile(rf"{_NUM}\s*-?\s*words?\b", re.I)
_WORD_CONTEXT = re.compile(
    r"\b(article|post|content|piece|submission|guest|length|long|word count|minimum|maximum)",
    re.I,
)


def _n(value: str) -> int:
    return int(re.sub(r"[,.\s]", "", value))


@dataclass(frozen=True)
class WordCountRule:
    min_words: int | None
    max_words: int | None
    text: str  # sentence it came from

    def __str__(self) -> str:
        if self.min_words and self.max_words:
            return f"{self.min_words}-{self.max_words} words"
        if self.min_words:
            return f"min {self.min_words} words"
        if self.max_words:
            return f"max {self.max_words} words"
        return ""


def word_count_rule(text: str) -> WordCountRule | None:
    """First explicit length rule ("at least 1,200 words", "800-1500 words", "1000+ words")."""
    for sentence in text_sentences(text):
        if "word" not in sentence.lower():
            continue
        lo = hi = None
        if m := _RANGE_WORDS.search(sentence):
            lo, hi = sorted((_n(m.group(1)), _n(m.group(2))))
        else:
            if m := _MIN_WORDS.search(sentence):
                lo = _n(m.group(2))
            elif m := _PLUS_WORDS.search(sentence):
                lo = _n(m.group(1) or m.group(2))
            if m := _MAX_WORDS.search(sentence):
                hi = _n(m.group(2))
            bare = lo is None and hi is None and _WORD_CONTEXT.search(sentence)
            if bare and (m := _BARE_WORDS.search(sentence)):
                lo = _n(m.group(1))  # "articles should be 1000 words" -> a minimum
        if (lo and 50 <= lo <= 20000) or (hi and 50 <= hi <= 20000):
            return WordCountRule(lo, hi, truncate(sentence, 300))
    return None


# --------------------------------------------------------------------- pricing

_MONEY = re.compile(
    r"(?:[$€£₹¥]\s?\d|\d+\s?(?:usd|eur|gbp|inr|dollars?|euros?|pounds?|rupees?)\b)", re.I
)
_NEGATION = re.compile(
    r"\b(no|not|never|don't|do not|doesn't|does not|won't|will not|without|nor|zero)\b", re.I
)
# Unambiguous on a guidelines page...
_FREE = re.compile(
    r"\b(free of (charge|cost)|free guest post|free to (submit|contribute|publish|write)|"
    r"(no|zero) (fees?|charges?|cost|payment)|"
    r"(don't|do not|never|won't|will not) (charge|ask for (any )?(money|payment|fees?))|"
    r"(don't|do not|never) (accept|take) (any )?(money|payment)s?(?! for))",
    re.I,
)
# ...and these only when the sentence is about posting ("subscribe for free tips" is not).
# "for free" ends the thought: in "for free directory submissions" something else is free.
_WEAK_FREE = re.compile(
    r"\b((is|are|it's|its|completely|totally|100%|absolutely) free(?! (from|of))\b|"
    r"for free\b(?=\s*($|[^\w\s]|(on|in|at|to|and|or|but|with|without|if|as|when|by|via|"
    r"through|here|now|today)\b)))",
    re.I,
)
# Somebody may do something: "we are free to edit your post", "feel free to submit". No price.
_PERMISSION = re.compile(
    r"\b(feel(ing)? free|"
    r"((you|we|they|i|authors?|writers?|contributors?|bloggers?|editors?|team|staff)"
    r"\s+(are|is|am|will be)|(you|we|they|i)['’](re|m))"
    r"(\s+(also|always|still|completely|totally|absolutely))?\s+free)\s+to\b",
    re.I,
)
_SPONSORED = re.compile(r"\bsponsor(ed|ship)\b|\badvertori", re.I)
_PAID = re.compile(
    r"\b(fees?|paid (guest )?(posts?|articles?|placements?|links?)|"
    r"we charge|charges? (a|an|for|of|per)|"
    r"our pricing|pricing (is|for|details|starts)|price (is|of|per|for|list)|our prices?|"
    r"payment (is|of|via|by|required|must|before)|"
    r"invoice|paypal)\b",  # "$50 per article" is found by its amount
    re.I,
)
# "we don't accept sponsored/paid posts" says nothing about what a guest post costs
_REFUSES_PAID = re.compile(
    r"\b(no|not|never|don't|do not|won't|will not)\b[^.]{0,30}"
    r"\b(accept|publish|allow|consider|offer)\b[^.]{0,20}\b(sponsored|paid|advertori)",
    re.I,
)
# The page turns payment down altogether: "We do not sell placements", "No paid placements".
# Then a line such as "Sponsored, paid or exchanged content" names what is refused.
_NO_PAID_CONTENT = re.compile(
    r"\bno (paid|sponsored) (guest )?(placements?|posts?|articles?|links?|content)\b|"
    r"\b(don't|do not|never|won't|will not)\b[^.]{0,20}\b(sell|accept|take|publish)\b[^.]{0,20}"
    r"\b(placements?|payments?|(paid|sponsored) (guest )?(posts?|articles?|content|links?))\b",
    re.I,
)
_OFFERS = re.compile(r"\b(accepts?|offers?|charges?|costs?|available|welcome)\b", re.I)
_WE_PAY_WRITERS = re.compile(
    r"\bwe (pay|compensate|offer) (our )?(writers|authors|contributors|you)\b|"
    r"\b(you will|you'll) (be paid|get paid|receive (a )?payment)",
    re.I,
)
_LINK_ATTRIBUTE = re.compile(r"\brel\b|nofollow|no-follow|dofollow|do-follow|\bugc\b", re.I)
_PRICING_TOPIC = re.compile(r"guest|post|article|publish|submi|link|content|write", re.I)
_GUEST_TOPIC = re.compile(r"guest|post|article|publish|submi|contribut|writ|content", re.I)


@dataclass(frozen=True)
class PricingInfo:
    pricing: Pricing
    source_text: str | None = None


def _classify_price_sentence(sentence: str) -> Pricing | None:
    price = _PERMISSION.sub(" ", sentence)
    if _FREE.search(price) or (_WEAK_FREE.search(price) and _GUEST_TOPIC.search(price)):
        return Pricing.FREE
    if _REFUSES_PAID.search(sentence) or _WE_PAY_WRITERS.search(sentence):
        return None
    if _LINK_ATTRIBUTE.search(sentence) and not _MONEY.search(sentence):
        return None  # rel="sponsored"/nofollow talk is the link classifier's business
    if _SPONSORED.search(sentence) and not _NEGATION.search(sentence):
        return Pricing.SPONSORED
    has_money = bool(_MONEY.search(sentence))
    priced = has_money or _PAID.search(sentence)
    if priced and not _NEGATION.search(sentence) and (has_money or _PRICING_TOPIC.search(sentence)):
        return Pricing.PAID
    return None


def pricing_info(text: str) -> PricingInfo:
    """Pricing exactly as stated, with the sentence(s) that state it.

    When a page states both a free option and a paid/sponsored one ("guest posts are free;
    sponsored posts cost $100"), the paid label wins and both sentences are kept, so
    nobody is surprised by a fee; the review queue can correct it.
    """
    found: dict[Pricing, str] = {}
    sentences = text_sentences(text)
    refuses = any(_NO_PAID_CONTENT.search(s) for s in sentences)
    for sentence in sentences:
        label = _classify_price_sentence(sentence)
        stated = _MONEY.search(sentence) or _OFFERS.search(sentence)
        if label in (Pricing.SPONSORED, Pricing.PAID) and refuses and not stated:
            continue
        if label and label not in found:
            found[label] = truncate(sentence, 300)
    if not found:
        return PricingInfo(Pricing.NOT_STATED)
    for label in (Pricing.SPONSORED, Pricing.PAID, Pricing.FREE):
        if label in found:
            others = [s for lbl, s in found.items() if lbl != label]
            return PricingInfo(label, " … ".join([found[label], *others])[:1000])
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------- topics

_TOPIC_HEADING = re.compile(
    r"\b(topics?|categories|niches?|subjects?|what (we|to) (write|publish|cover)|"
    r"we (accept|cover|publish|are looking for)|areas)\b",
    re.I,
)
_NOT_TOPIC_HEADING = re.compile(r"\b(don't|do not|not accept|avoid|won't|excluded?|reject)", re.I)
_TOPIC_SENTENCE = re.compile(
    r"\b(?:accept(?:ing)?|welcome|publish|looking for|interested in|cover(?:ing)?|write about)"
    r"\b[^.:]{0,60}?\b(?:on|about|related to|in the (?:field|area)s? of|covering|around|"
    r"in|for)\s+(?:topics? (?:like|such as|including)\s+|the following topics:?\s*)?"
    r"(?P<list>[^.!?\n]{3,300})",
    re.I,
)
_TOPIC_LIST_SENTENCE = re.compile(
    r"\b(?:topics?|categories|niches|subjects)\b[^.:]{0,40}?(?:include|are|like|such as|:)\s*"
    r"(?P<list>[^.!?\n]{3,300})",
    re.I,
)
_SPLIT_TOPICS = re.compile(r",|;|/|\band\b|\bor\b|&|\|", re.I)
_TOPIC_STOP = re.compile(
    r"^(etc|more|many more|others?|other topics|similar|the like|related topics|anything|"
    r"any topic|all|topics?|articles?|posts?|guest posts?|content|our (blog|site|readers?))$",
    re.I,
)
_NOT_A_TOPIC = re.compile(r"\b(we|us|our|you|your|i|my)\b|['’](ll|re|ve)\b", re.I)
_TOPIC_LABEL = re.compile(r"\b(topics|accept|looking for|write about|niches|subjects)\b", re.I)
_TOPIC_STRIP = re.compile(
    r"^(the|a|an|topics? (like|such as|including)|such as|like|including)\s+", re.I
)


def _clean_topic(raw: str) -> str | None:
    topic = " ".join(raw.split()).strip(" -–—:·•*\"'()[]")
    topic = _TOPIC_STRIP.sub("", topic).strip(" .")
    if not topic or len(topic) > MAX_TOPIC_CHARS or _TOPIC_STOP.match(topic):
        return None
    if len(topic.split()) > 6 or not re.search(r"[A-Za-z]", topic):
        return None
    if _NOT_A_TOPIC.search(topic):  # part of a sentence: "your pitch", "we'll provide the terms"
        return None
    return topic


def _split_topics(text: str) -> list[str]:
    return [t for raw in _SPLIT_TOPICS.split(text) if (t := _clean_topic(raw))]


_LABEL_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "strong", "b")


def _topics_from_lists(root: Tag) -> list[str]:
    """<ul>/<ol> lists that follow a 'Topics we accept' style heading or paragraph."""
    out: list[str] = []
    label_text = ""
    for lst in root.find_all([*_LABEL_TAGS, "ul", "ol"]):  # in page order
        if lst.name in _LABEL_TAGS:
            label_text = lst.get_text(" ", strip=True)
            continue
        if not _TOPIC_HEADING.search(label_text) or _NOT_TOPIC_HEADING.search(label_text):
            continue
        rows = lst.find_all("li", recursive=False)
        if all(li.find("a") for li in rows) and not _TOPIC_LABEL.search(label_text):
            continue  # links to the blog's own categories
        items = [li.get_text(" ", strip=True) for li in rows]
        if not items or len(items) > 60 or sum(len(i) > 80 for i in items) > len(items) / 2:
            continue  # long items are rules, not topics
        for item in items:
            for topic in _split_topics(item.split(":")[0]) if len(item) > 40 else [item]:
                cleaned = _clean_topic(topic)
                if cleaned:
                    out.append(cleaned)
    return out


def _topics_from_sentences(text: str) -> list[str]:
    out: list[str] = []
    for sentence in text_sentences(text):
        if _NOT_TOPIC_HEADING.search(sentence):
            continue
        m = _TOPIC_LIST_SENTENCE.search(sentence) or _TOPIC_SENTENCE.search(sentence)
        # a pronoun means the match ran into the rest of the sentence
        if m and re.search(r",|\band\b|&", m["list"]) and not _NOT_A_TOPIC.search(m["list"]):
            out.extend(_split_topics(m.group("list")))
    return out


def accepted_topics(html: str, text: str) -> list[str]:
    root = main_content(soup_of(html))
    topics = _topics_from_lists(root) + _topics_from_sentences(text)
    seen: set[str] = set()
    out: list[str] = []
    for topic in topics:
        key = topic.lower()
        if key not in seen:
            seen.add(key)
            out.append(topic)
    return out[:MAX_TOPICS]


# ------------------------------------------------------------------------ main


@dataclass
class Guidelines:
    url: str
    text: str
    summary: str | None = None
    topics: list[str] = field(default_factory=list)
    word_count: WordCountRule | None = None
    pricing: PricingInfo = field(default_factory=lambda: PricingInfo(Pricing.NOT_STATED))

    @property
    def word_count_rule(self) -> str | None:
        return str(self.word_count) if self.word_count else None


def extract_guidelines(
    url: str, html: str, summariser: Summariser | None = None
) -> Guidelines | None:
    """None when the page is not the site's own invitation to guest authors."""
    if not is_invitation(url, html):
        return None
    text = clean_text(html)
    summariser = summariser or KeySentenceSummariser()
    return Guidelines(
        url=url,
        text=text,
        summary=summariser.summarise(text),
        topics=accepted_topics(html, text),
        word_count=word_count_rule(text),
        pricing=pricing_info(text),
    )
