from pathlib import Path

import pytest

from prospector.extractors.guidelines import (
    accepted_topics,
    extract_guidelines,
    pricing_info,
    word_count_rule,
)
from prospector.extractors.text import clean_text
from prospector.storage.models import Pricing

SITE = Path(__file__).resolve().parents[1] / "fixtures" / "site"
EXTRACT = Path(__file__).resolve().parents[1] / "fixtures" / "extract"


def test_fixture_write_for_us_page() -> None:
    url = "https://examplesite.com/write-for-us/"
    g = extract_guidelines(url, (SITE / "write-for-us.html").read_text(encoding="utf-8"))
    assert g is not None and g.url == url
    assert g.topics == ["SEO", "content marketing", "PPC", "analytics"]
    assert g.word_count_rule == "min 1200 words"
    assert g.word_count.text == "Articles must be at least 1,200 words and 100% original."
    assert g.pricing.pricing == Pricing.FREE
    assert g.pricing.source_text == "Guest posting is free."
    assert "1,200 words" in g.summary and "dofollow link" in g.summary


def test_rich_guidelines_page() -> None:
    g = extract_guidelines(
        "https://ledgerlabs.io/contribute/",
        (EXTRACT / "guidelines_rich.html").read_text(encoding="utf-8"),
    )
    assert g is not None
    # list after "Topics we accept"; the "do not accept" list is ignored
    assert g.topics == ["Personal finance", "Small business accounting", "Fintech & payments",
                        "Tax planning"]  # fmt: skip
    assert g.word_count_rule == "1500-2500 words"
    # free guest posts + paid sponsored option -> the paid label wins, both sentences kept
    assert g.pricing.pricing == Pricing.SPONSORED
    assert g.pricing.source_text.startswith("Sponsored posts are available for $150 per post.")
    assert "free of charge" in g.pricing.source_text
    # sidebar / nav text is not part of the guidelines
    assert "newsletter" not in g.text and "Home" not in g.text.splitlines()


def test_not_a_guidelines_page() -> None:
    assert extract_guidelines("https://x.com/", "<main><h1>Not found</h1></main>") is None
    about = (
        "<main><h1>What is guest posting?</h1><p>Most blogs accept guest posts for free.</p></main>"
    )
    assert extract_guidelines("https://x.com/blog/what-is-guest-posting/", about) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Articles must be at least 1,200 words.", "min 1200 words"),
        ("Minimum 800 words per article.", "min 800 words"),
        ("A minimum of 1000 words is required.", "min 1000 words"),
        ("Posts should be 1500+ words.", "min 1500 words"),
        ("Write 2000 words or more.", "min 2000 words"),
        ("Content should be between 800 and 1,500 words.", "800-1500 words"),
        ("Length: 1000-2000 words.", "1000-2000 words"),
        ("Keep it 1,500 to 1,000 words.", "1000-1500 words"),
        ("Posts up to 3000 words.", "max 3000 words"),
        ("No more than 2,500 words please.", "max 2500 words"),
        ("At least 700 words and no more than 2000 words.", "700-2000 words"),
        ("Articles should be 1000 words long.", "min 1000 words"),
        ("The post title must be under 60 characters.", None),
        ("We have 10 words of advice.", None),  # below the plausible range
        ("We published 25,000 words last year in total.", None),
        ("", None),
    ],
)
def test_word_count_rule(text, expected) -> None:
    rule = word_count_rule(text)
    assert (str(rule) if rule else None) == expected


@pytest.mark.parametrize(
    ("text", "pricing"),
    [
        ("Guest posting is free.", Pricing.FREE),
        ("We publish guest posts free of charge.", Pricing.FREE),
        ("We don't charge for guest posts.", Pricing.FREE),
        ("There is no fee to submit.", Pricing.FREE),
        ("We never ask for payment.", Pricing.FREE),
        ("Each guest post costs $50.", Pricing.PAID),
        ("Publishing fee: 40 USD per article.", Pricing.PAID),
        ("We charge a small editorial fee for every post.", Pricing.PAID),
        ("Payment via PayPal is required before publishing.", Pricing.PAID),
        ("Sponsored posts are welcome.", Pricing.SPONSORED),
        ("For sponsored content, see our media kit.", Pricing.SPONSORED),
        # not stated
        ("We do not accept sponsored posts or paid links.", Pricing.NOT_STATED),
        ("We don't accept paid guest posts.", Pricing.NOT_STATED),
        ("We pay our writers $100 per article.", Pricing.NOT_STATED),
        ('All outbound links get rel="sponsored".', Pricing.NOT_STATED),
        ("We accept articles on cost optimisation and pricing strategy.", Pricing.NOT_STATED),
        ("Your article must be free from grammar mistakes.", Pricing.NOT_STATED),
        ("Subscribe for free tips.", Pricing.NOT_STATED),
        ("", Pricing.NOT_STATED),
    ],
)
def test_pricing(text, pricing) -> None:
    info = pricing_info(text)
    assert info.pricing == pricing
    if pricing == Pricing.NOT_STATED:
        assert info.source_text is None
    else:
        assert info.source_text == text


@pytest.mark.parametrize(
    ("html", "topics"),
    [
        (
            "<p>We accept guest posts on SEO, content marketing and email.</p>",
            ["SEO", "content marketing", "email"],
        ),
        (
            "<p>Topics include: travel, food, and culture.</p>",
            ["travel", "food", "culture"],
        ),
        (
            "<p>We are looking for articles about remote work, hiring or HR tech.</p>",
            ["remote work", "hiring", "HR tech"],
        ),
        (
            "<h3>Categories</h3><ul><li>Design</li><li>UX / UI</li><li>etc.</li></ul>",
            ["Design", "UX / UI"],  # short list items stay whole
        ),
        ("<h3>What we don't accept</h3><ul><li>CBD</li><li>Gambling</li></ul>", []),
        (
            "<h3>Rules</h3><ul><li>Original content only</li><li>Add images</li></ul>",
            [],
        ),
        ("<p>We accept guest posts on marketing.</p>", []),  # no list, too vague
    ],
)
def test_topics(html, topics) -> None:
    from prospector.extractors.text import clean_text

    page = f"<html><body><main>{html}</main></body></html>"
    assert accepted_topics(page, clean_text(page)) == topics


# ------------------------------------------- seen on real pages in the first live run


CARDS = """<html><body><nav>Home Courses</nav>
<h1>Write for us</h1><p>Join our contributors and share your knowledge with thousands of
learners. Your guest post is reviewed within a week, and articles need at least 900 words.
All links in guest posts are nofollow.</p>
<div class="grid"><article class="card"><h3>Web Development</h3><p>HTML, CSS, JavaScript, React,
Vue</p></article><article class="card"><h3>Careers</h3><p>Interview tips</p></article></div>
</body></html>"""


def test_a_small_article_card_is_not_the_main_content() -> None:
    g = extract_guidelines("https://x.com/write-for-us", CARDS)
    assert g is not None, "the page was taken for a 65-character card and ignored"
    assert g.word_count_rule == "min 900 words" and "nofollow" in g.text


REFUSED = """What we turn down
Sponsored, paid or exchanged content
We do not sell placements, accept payment for articles, swap links or publish partner content."""


@pytest.mark.parametrize(
    ("text", "pricing"),
    [
        (REFUSED, Pricing.NOT_STATED),
        ("Guest posts. No paid placements.\nSponsored content", Pricing.NOT_STATED),
        ("We do not accept sponsored posts. A paid article costs $90.", Pricing.PAID),
        ("The blog accepts paid guest posts and sponsored articles.", Pricing.SPONSORED),
        ("Write at least 800-1200 words per article", Pricing.NOT_STATED),
        ("We ask for $50 per article.", Pricing.PAID),
    ],
)
def test_refused_paid_content_is_not_an_offer(text, pricing) -> None:
    assert pricing_info(text).pricing == pricing


def test_sentence_fragments_and_category_links_are_not_topics() -> None:
    page = """<main><p>If you are interested in a paid article, mention that clearly in your
    pitch, and we'll provide the available pricing and terms.</p>
    <p>Where your topic lives, and all our categories</p>
    <ul><li><a href="/blog/crm/">Articles in CRM</a></li><li><a href="/blog/erp/">ERP</a></li></ul>
    <h3>Topics we accept</h3><ul><li><a href="/seo/">SEO</a></li><li>Web design</li></ul></main>"""
    assert accepted_topics(page, clean_text(page)) == ["SEO", "Web design"]


@pytest.mark.parametrize(
    "text",
    [
        # somebody is allowed to do something: not a price
        "Once your article is published, we are free to make changes as required.",
        "After you submit your post, we're free to edit it.",
        "Our editors are always free to shorten an article.",
        "You are free to write about any topic related to gardening.",
        "You’re also free to publish the article on your own blog later.",
        "Authors are free to submit more than one article.",
        "If this is you, feel free to submit an article.",
        # something else is free, not the guest post
        "Why do you ask for a badge for free directory submissions?",
    ],
)
def test_free_that_is_not_about_the_price(text) -> None:
    info = pricing_info(text)
    assert info.pricing == Pricing.NOT_STATED
    assert info.source_text is None


@pytest.mark.parametrize(
    "text",
    [
        "It is free to submit an article.",
        "Free to submit, free to publish.",
        "Guest posts are free to publish on our blog.",
        "You can publish your article for free.",
        "You can post for free on our blog.",
        "We publish guest posts for free, but we are selective.",
        "Feel free to submit an article: guest posts are free of charge.",
        "We are free to edit your post, and publishing is free.",
        "We publish at no charge, but are highly selective about the articles.",
    ],
)
def test_a_free_guest_post_is_still_found(text) -> None:
    assert pricing_info(text).pricing == Pricing.FREE


def test_permission_does_not_hide_the_price() -> None:
    info = pricing_info("You are free to write about any topic. Each guest post costs $50.")
    assert info.pricing == Pricing.PAID
    assert info.source_text == "Each guest post costs $50."
