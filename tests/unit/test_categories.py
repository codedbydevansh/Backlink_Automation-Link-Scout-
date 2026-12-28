"""What a site is about, from its own words."""

from __future__ import annotations

import pytest

from prospector.extractors.categories import CATEGORIES, GENERAL, categorise
from prospector.storage.models import Website
from prospector.storage.repositories import Repos


@pytest.mark.parametrize(
    ("texts", "category"),
    [
        ({"name": "Digital Marketing Weekly"}, "Marketing & SEO"),
        ({"name": "Green Kitchen", "topics": ["Recipes", "Healthy food"]}, "Food & drink"),
        ({"topics": ["WordPress", "Web design", "JavaScript"]}, "Web development & design"),
        ({"topics": ["Machine learning", "Artificial intelligence"]}, "AI & data"),
        ({"name": "Home & Design Magazine"}, "Home & garden"),
        (
            {"titles": ["Five hotels in Rome", "A trip to Peru", "Cheap flights"]},
            "Travel",
        ),
        ({"summary": "We publish articles on any topic."}, GENERAL),
        (
            {"topics": ["Travel", "Food", "Fashion", "Health", "Finance", "Sports", "Law"]},
            GENERAL,
        ),
        # not enough to tell: better no category than a wrong one
        ({}, None),
        ({"name": "The Junto"}, None),
        ({"topics": ["fintech"]}, None),
        ({"titles": ["Our new office", "How we work", None]}, None),
        ({"summary": "You may write about any topic related to writing."}, None),
    ],
)
def test_category(texts, category) -> None:
    assert categorise(**texts) == category
    assert category is None or category in CATEGORIES


def test_words_inside_other_words_do_not_count() -> None:
    assert categorise(topics=["Air and rain", "Said and paid", "Main aim"]) is None  # "ai"


def test_only_the_start_of_an_endless_text_is_read() -> None:
    assert categorise(name="Travel " + "x " * 500_000) == "Travel"
    assert categorise(name="x " * 500_000 + "travel", topics=["y " * 500_000 + "hotels"]) is None


def _site(repos: Repos, domain: str, **more) -> int:
    site = repos.websites.upsert(domain, status="crawled", **more)
    repos.guest_post_pages.upsert(
        site, f"https://{domain}/write", accepted_topics=["SEO", "Link building"]
    )
    return site


def test_a_category_set_by_hand_stays(repos: Repos) -> None:
    site = _site(repos, "a.com")
    repos.websites.set_found_category(site, "Travel")
    assert repos.websites.s.get(Website, site, populate_existing=True).category == "Travel"
    repos.websites.s.get(Website, site).category_by_hand = True
    repos.websites.s.flush()
    repos.websites.set_found_category(site, "Law")
    assert repos.websites.s.get(Website, site, populate_existing=True).category == "Travel"


def test_sites_from_before_get_a_category_without_a_crawl(repos: Repos) -> None:
    plain = _site(repos, "a.com")
    by_hand = _site(repos, "b.com", category_by_hand=True)  # "not known" was a choice
    nothing = repos.websites.upsert("c.com", status="crawled")
    assert repos.websites.fill_categories() == 1
    repos.websites.s.flush()
    found = [
        repos.websites.s.get(Website, i, populate_existing=True).category
        for i in (plain, by_hand, nothing)
    ]
    assert found == ["Marketing & SEO", None, None]
    assert repos.websites.fill_categories() == 0
