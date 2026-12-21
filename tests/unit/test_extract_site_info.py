from pathlib import Path

import pytest

from prospector.crawler.html import soup_of
from prospector.extractors.countries import canonical_country, find_countries
from prospector.extractors.site_info import (
    extract_site_info,
    language,
    site_name,
    stated_country,
)

SITE = Path(__file__).resolve().parents[1] / "fixtures" / "site"
EXTRACT = Path(__file__).resolve().parents[1] / "fixtures" / "extract"

ENGLISH = (
    "Practical marketing advice for small businesses. We publish new articles every week "
    "about search engine optimisation, content strategy and analytics, written by our "
    "editors and by guest contributors from around the world."
)
GERMAN = (
    "Praktische Marketingtipps für kleine Unternehmen. Wir veröffentlichen jede Woche neue "
    "Artikel über Suchmaschinenoptimierung, Content-Strategie und Webanalyse, geschrieben "
    "von unserer Redaktion und von Gastautoren aus der ganzen Welt."
)


def test_fixture_site() -> None:
    info = extract_site_info(
        "examplesite.com",
        (SITE / "home.html").read_text(encoding="utf-8"),
        other_pages=[(SITE / "about.html").read_text(encoding="utf-8")],
    )
    assert info.site_name == "Growth Notes"  # og:site_name
    assert info.language == "en" and info.language_source == "html-lang"  # from en-GB
    assert info.country == "India"
    assert "based in Pune, India" in info.country_evidence


def test_country_from_json_ld() -> None:
    info = extract_site_info("ledgerlabs.io", (EXTRACT / "contact_rich.html").read_text("utf-8"))
    assert info.country == "United States"
    assert info.country_evidence == "schema.org addressCountry: US"


@pytest.mark.parametrize(
    ("head", "domain", "expected"),
    [
        ('<meta property="og:site_name" content=" Growth  Notes ">', "x.com", "Growth Notes"),
        ('<meta name="application-name" content="AppName">', "x.com", "AppName"),
        (
            '<script type="application/ld+json">{"@type":"WebSite","name":"LD Name"}</script>',
            "x.com",
            "LD Name",
        ),
        ("<title>Growth Notes | Marketing Blog</title>", "x.com", "Growth Notes"),
        ("<title>The best SEO tips - Growth Notes</title>", "growthnotes.com", "Growth Notes"),
        ("<title>Solo Title</title>", "x.com", "Solo Title"),
        ("", "x.com", None),
    ],
)
def test_site_name(head, domain, expected) -> None:
    assert site_name(soup_of(f"<html><head>{head}</head></html>"), domain) == expected


@pytest.mark.parametrize(
    ("html", "text", "header", "expected"),
    [
        ('<html lang="de-DE">', "", None, ("de", "html-lang")),
        ('<html lang="EN_us">', "", None, ("en", "html-lang")),
        ('<html xml:lang="fr">', "", None, ("fr", "html-lang")),
        (
            '<html><meta http-equiv="Content-Language" content="es">',
            "",
            None,
            ("es", "meta"),
        ),
        ("<html>", "", "it, en", ("it", "meta")),
        ('<html lang="x-default">', ENGLISH, None, ("en", "detected")),  # junk lang value
        ("<html>", ENGLISH, None, ("en", "detected")),
        ("<html>", GERMAN, None, ("de", "detected")),
        ("<html>", "too short", None, (None, "none")),
    ],
)
def test_language(html, text, header, expected) -> None:
    assert language(soup_of(html), text, header) == expected


@pytest.mark.parametrize(
    ("text", "country"),
    [
        ("We are a small team based in Berlin, Germany.", "Germany"),
        ("Headquartered in London, UK since 2010.", "United Kingdom"),
        ("A UK-based publication for founders.", "United Kingdom"),
        ("We operate out of Austin, Texas, USA.", "United States"),
        ("Address: 12 Main Road, Bengaluru 560001, India", "India"),
        ("Our offices in Toronto (Canada) and Paris.", "Canada"),
        # not stated -> nothing, even if a country is mentioned
        ("We write about marketing trends in India and Brazil.", None),
        ("Our readers come from the United States and Canada.", None),
        ("We are based in Pune.", None),
        ("", None),
    ],
)
def test_stated_country(text, country) -> None:
    assert stated_country([text])[0] == country


def test_country_helpers() -> None:
    assert canonical_country("in") == "India"
    assert canonical_country("U.K.") == "United Kingdom"
    assert canonical_country("the netherlands") == "Netherlands"
    assert canonical_country("Atlantis") is None
    assert find_countries("from USA, uk and Viet Nam") == ["United States", "Vietnam"]
    assert find_countries("Indiana Jones") == []  # whole words only
