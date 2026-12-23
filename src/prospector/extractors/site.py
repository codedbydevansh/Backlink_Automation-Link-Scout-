"""Run every extractor over one crawled site."""

from __future__ import annotations

from dataclasses import dataclass, field

from prospector.classifier.final import Classification
from prospector.crawler.fetcher import FetchedPage
from prospector.extractors.articles import ArticleData, extract_article
from prospector.extractors.contacts import FoundContact, extract_contacts
from prospector.extractors.guidelines import Guidelines, extract_guidelines
from prospector.extractors.site_info import SiteInfo, extract_site_info
from prospector.extractors.summariser import Summariser

CONTACT_PAGE_ROLES = ("home", "guidelines", "contact", "about")


@dataclass
class SiteExtraction:
    info: SiteInfo
    guidelines: Guidelines | None = None
    contacts: list[FoundContact] = field(default_factory=list)
    articles: list[ArticleData] = field(default_factory=list)
    classification: Classification | None = None  # filled in by the pipeline


def extract_site(
    domain: str,
    pages: dict[str, FetchedPage],
    articles: list[FetchedPage],
    summariser: Summariser | None = None,
) -> SiteExtraction:
    """``pages``: role -> page, as collected by the crawler (home, guidelines, contact...)."""
    home = pages.get("home")
    about_contact = [pages[r].text for r in ("about", "contact") if r in pages]
    info = (
        extract_site_info(
            domain,
            home.text,
            other_pages=about_contact,
            content_language=home.headers.get("content-language"),
        )
        if home is not None
        else SiteInfo()
    )

    guidelines = None
    if (page := pages.get("guidelines")) is not None:
        guidelines = extract_guidelines(page.final_url, page.text, summariser)

    contact_pages = {
        role: (pages[role].final_url, pages[role].text)
        for role in CONTACT_PAGE_ROLES
        if role in pages and not (role == "guidelines" and guidelines is None)
    }
    contacts = extract_contacts(domain, contact_pages)

    extracted = [
        extract_article(page.final_url, page.text, domain, page.headers, listed=page.listed_as)
        for page in articles
    ]
    return SiteExtraction(info, guidelines, contacts, extracted)
