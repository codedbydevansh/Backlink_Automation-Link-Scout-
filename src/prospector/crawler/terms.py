"""Terms-of-service check: does the site forbid scraping / crawlers / automated access?

A sentence counts as a prohibition when it mentions automated access (scraper, crawler,
spider, robot, bot, automated means, data mining, harvesting...) *and* a prohibition
(may not, must not, prohibited, without permission...). The exact sentence is returned
as evidence.
"""

from __future__ import annotations

import re

from prospector.crawler.html import sentences

_AUTOMATION = re.compile(
    r"\b("
    r"scrap(e|es|ed|ing|er|ers)"
    r"|crawl(s|ed|er|ers|ing)?"
    r"|spider(s|ing)?"
    r"|robots?(?!\.txt)"
    r"|bots?"
    r"|automated\s+(means|access|systems?|tools?|queries|programs?|software|scripts?|devices?|processes?|methods?)"
    r"|data[\s-]?mining"
    r"|(web[\s-]?)?harvest(ing)?"
    r")\b",
    re.I,
)
_PROHIBITION = re.compile(
    r"\b("
    r"(may|must|shall|will|can)\s+not|cannot|can't|won't|do\s+not|don't|not\s+(permitted|allowed)"
    r"|prohibit(s|ed|ion)?|forbid(s|den)?|banned|disallow(s|ed)?|not\s+authori[sz]ed"
    r"|without\s+(our\s+|the\s+)?(prior\s+|express\s+)?(written\s+)?(permission|consent|authori[sz]ation)"
    r"|agree\s+not\s+to"
    r")\b",
    re.I,
)
# Sentences that mention robots.txt / search engines in an allowing way are not bans.
_ALLOWING = re.compile(r"search engines? (may|are allowed|can)|robots\.txt", re.I)

MAX_EVIDENCE = 500


def find_scraping_prohibition(text: str) -> str | None:
    """Return the first sentence that clearly forbids automated access, else None."""
    for sentence in sentences(text):
        if len(sentence) > 2000:
            continue
        if _ALLOWING.search(sentence):
            continue
        if _AUTOMATION.search(sentence) and _PROHIBITION.search(sentence):
            return sentence[:MAX_EVIDENCE]
    return None
