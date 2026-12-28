"""What is a site about? One category from a fixed list, by the words the site itself uses:
the topics it accepts, the titles of its articles, its name and its guidelines.

The niche is something else: the topic of the search that found the site.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

GENERAL = "General"  # takes articles about everything
_WORDS: dict[str, str] = {
    "Marketing & SEO": r"seo|search engine optimi[sz]ation|(digital|content|email|affiliate|"
    r"inbound|influencer|social media|growth) marketing|marketing|marketers?|advertis\w+|ppc|"
    r"branding|copywriting|link building|backlinks?|social media",
    "AI & data": r"ai|artificial intelligence|machine learning|deep learning|chatgpt|llms?|"
    r"generative|data (science|analytics|engineering)|automation|robotics",
    "Web development & design": r"web ?(develop\w+|design\w*|apps?)|website (design|development)|"
    r"wordpress|javascript|react|php|css|html|front-?end|back-?end|programming|coding|"
    r"software development|app development|ui|ux|ui/ux|graphic design|hosting|developers?",
    "Technology": r"tech|technology|technologies|gadgets?|software|saas|cloud|cyber ?security|"
    r"blockchain|iot|mobile apps?|hardware|computers?|apps?",
    "Business": r"business(es)?|entrepreneurs?(hip)?|start-?ups?|leadership|management|b2b|"
    r"small business|productivity|sales|human resources|hr|supply chain|logistics",
    "Finance": r"financ\w+|invest(ing|ments?|ors?)|bank(ing|s)?|loans?|insurance|crypto\w*|bitcoin|"
    r"trading|tax(es)?|accounting|fintech|personal finance|stocks?|mortgages?",
    "Health & fitness": r"health\w*|fitness|medical|medicine|wellness|nutrition|diets?|yoga|"
    r"mental health|workouts?|dental|nursing|patients?|exercise",
    "Education & careers": r"education\w*|teach(ing|ers?)|students?|schools?|colleges?|"
    r"universit\w+|learning|courses?|careers?|jobs?|e-?learning|study|exams?|recruitment",
    "Travel": r"travel\w*|tourism|hotels?|destinations?|vacations?|trips?|flights?|backpacking",
    "Food & drink": r"food|recipes?|cooking|restaurants?|coffee|wine|baking|beverages?|cuisine",
    "Home & garden": r"home (& |and )?(decor|improvement|design|renovation|garden)|interiors?|"
    r"interior design|decor\w*|garden\w*|furniture|kitchens?|diy|landscap\w+|renovat\w+|"
    r"architecture|remodel\w*",
    "Real estate": r"real estate|propert(y|ies)|realtors?|housing|home buy(ing|ers?)|landlords?",
    "Fashion & beauty": r"fashion|beauty|makeup|skin ?care|hair ?(care|styles?)?|jewell?ery|"
    r"cosmetics",
    "Family & lifestyle": r"lifestyle|parent(ing|s)|famil(y|ies)|relationships?|weddings?|pets?|"
    r"dogs?|cats?|kids|children|self[- ]improvement|spiritual\w*|hobb(y|ies)",
    "Entertainment & sports": r"entertainment|movies?|films?|music|celebrit\w+|gam(es?|ing)|"
    r"sports?|football|cricket|photography|anime",
    "News & politics": r"news|politics|current affairs|journalism|government|policy",
    "Law": r"law|legal|lawyers?|attorneys?|immigration",
    "Science & environment": r"science|environment\w*|climate|energy|solar|sustainab\w+|nature|"
    r"biology|physics|agricultur\w+|farming",
    "Shopping & e-commerce": r"e-?commerce|shopping|retail|shopify|woocommerce|magento|"
    r"online stores?|dropshipping",
    "Automotive": r"automotive|automobiles?|cars?|vehicles?|motorcycles?|trucks?|auto repair",
}  # fmt: skip
CATEGORIES = (*sorted(_WORDS), GENERAL)
_PATTERNS = {name: re.compile(rf"\b(?:{words})\b", re.I) for name, words in _WORDS.items()}
_ANYTHING = re.compile(
    r"\b(any|all|various|multiple|wide range of) (topics?|categor\w+|niches?)\b"
    r"(?! (related|relat\w+|about|on|in|within|of)\b)",
    re.I,
)

LONGEST = 500  # characters read of each text; a page can have a "title" of a megabyte
ENOUGH = 3  # points; one accepted topic or a word in two titles does not prove it
BROAD = 6  # so many different fields among the accepted topics ...
LEADS = 0.3  # ... and none of them with this share: the site takes everything


def categorise(
    *,
    name: str | None = None,
    topics: Iterable[str] = (),
    titles: Iterable[str | None] = (),
    summary: str | None = None,
) -> str | None:
    """The category with the most support, or None when the texts do not tell."""
    topics = [t[:LONGEST] for t in dict.fromkeys(topics) if t]
    accepted = dict.fromkeys(_PATTERNS, 0)
    for topic in topics:
        for category, pattern in _PATTERNS.items():
            accepted[category] += bool(pattern.search(topic))
    points = {c: 2 * n for c, n in accepted.items()}
    for text, worth in [(name, 3), (summary, 1), *((t, 1) for t in titles)]:
        for category, pattern in _PATTERNS.items():
            points[category] += worth * bool(text and pattern.search(text[:LONGEST]))
    best = max(points, key=lambda c: points[c])  # a tie: the first in the list above
    fields = [n for n in accepted.values() if n]
    if len(fields) >= BROAD and max(fields) / sum(fields) < LEADS:
        return GENERAL
    if points[best] < ENOUGH:
        return GENERAL if summary and _ANYTHING.search(summary) else None
    return best
