from pathlib import Path

import pytest

from prospector.extractors.contacts import (
    _social,
    decode_cfemail,
    deobfuscate,
    extract_contacts,
)
from prospector.storage.models import ContactType

SITE = Path(__file__).resolve().parents[1] / "fixtures" / "site"
EXTRACT = Path(__file__).resolve().parents[1] / "fixtures" / "extract"
EX = "https://examplesite.com"
LL = "https://ledgerlabs.io"


def _read(folder: Path, name: str) -> str:
    return (folder / name).read_text(encoding="utf-8")


def _values(contacts, kind):
    return [(c.value, c.source_url) for c in contacts if c.type == kind]


def test_fixture_site_contacts() -> None:
    contacts = extract_contacts(
        "examplesite.com",
        {
            "home": (f"{EX}/", _read(SITE, "home.html")),
            "guidelines": (f"{EX}/write-for-us/", _read(SITE, "write-for-us.html")),
            "contact": (f"{EX}/contact/", _read(SITE, "contact.html")),
            "about": (f"{EX}/about/", _read(SITE, "about.html")),
        },
    )
    assert _values(contacts, ContactType.EMAIL) == [
        ("hello@examplesite.com", f"{EX}/contact/"),  # contact page wins over home
        ("editor@examplesite.com", f"{EX}/write-for-us/"),  # "editor [at] ... [dot] com"
    ]
    assert _values(contacts, ContactType.FORM) == [(f"{EX}/contact/", f"{EX}/contact/")]
    assert _values(contacts, ContactType.SOCIAL) == [("https://twitter.com/growthnotes", f"{EX}/")]
    # "edited by Priya Sharma" is on the About page only -> not an explicit listing
    assert _values(contacts, ContactType.EDITOR) == []
    assert all(c.source_url for c in contacts)


def test_rich_pages() -> None:
    contacts = extract_contacts(
        "ledgerlabs.io",
        {
            "guidelines": (f"{LL}/contribute/", _read(EXTRACT, "guidelines_rich.html")),
            "contact": (f"{LL}/contact/", _read(EXTRACT, "contact_rich.html")),
        },
    )
    emails = _values(contacts, ContactType.EMAIL)
    assert emails == [
        ("pitch@ledgerlabs.io", f"{LL}/contact/"),  # Cloudflare-protected
        ("ledgerlabs.media@gmail.com", f"{LL}/contact/"),  # off-domain but "Contact us at"
        ("pitches@ledgerlabs.io", f"{LL}/contribute/"),  # pitches(at)ledgerlabs(dot)io
    ]
    # dropped: support@bighost.com (no contact cue), name@example.com, logo@2x.png
    assert not any("bighost" in v or "example.com" in v or "png" in v for v, _ in emails)

    assert _values(contacts, ContactType.FORM) == [
        (f"{LL}/contact/", f"{LL}/contact/"),  # textarea form; the search form is ignored
        ("https://docs.google.com/forms/d/e/1FAIpQ/viewform", f"{LL}/contribute/"),
    ]
    assert [v for v, _ in _values(contacts, ContactType.SOCIAL)] == [
        "https://x.com/ledgerlabs",
        "https://youtube.com/@ledgerlabs",
        "https://instagram.com/ledgerlabs",
        "https://linkedin.com/company/ledger-labs",
    ]  # share/intent links ignored
    assert _values(contacts, ContactType.EDITOR) == [
        ("Maria Gonzalez", f"{LL}/contact/"),
        ("Daniel O'Connor", f"{LL}/contribute/"),
    ]


def test_off_domain_email_only_on_explicit_pages() -> None:
    page = "<p>Contact us at team.mysite@gmail.com</p>"
    on_home = extract_contacts("mysite.com", {"home": ("https://mysite.com/", page)})
    on_contact = extract_contacts("mysite.com", {"contact": ("https://mysite.com/c/", page)})
    assert on_home == []
    assert [c.value for c in on_contact] == ["team.mysite@gmail.com"]


def test_subdomain_email_is_same_site() -> None:
    page = "<p>Write to news@mail.mysite.co.uk with ideas.</p>"
    found = extract_contacts("mysite.co.uk", {"home": ("https://mysite.co.uk/", page)})
    assert [c.value for c in found] == ["news@mail.mysite.co.uk"]


def test_mailto_variants() -> None:
    page = (
        '<a href="mailto:Hello@MySite.com?subject=Guest%20post">Email</a>'
        '<a href="mailto:%20info%40mysite.com">x</a>'
    )
    found = extract_contacts("mysite.com", {"home": ("https://mysite.com/", page)})
    assert [c.value for c in found] == ["hello@mysite.com", "info@mysite.com"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("name [at] site [dot] com", ["name@site.com"]),
        ("name(at)site(dot)com", ["name@site.com"]),
        ("name (at) site (dot) co (dot) uk", ["name@site.co.uk"]),
        ("name{at}site.com", ["name@site.com"]),
        ("first.last [@] my-site [.] org", ["first.last@my-site.org"]),
        ("editor AT site DOT com", ["editor@site.com"]),
        ("NAME [AT] Site [DOT] Com", ["name@site.com"]),
        ("we meet at example.com events", []),  # prose, not an address
        ("look at this dot", []),
    ],
)
def test_deobfuscate(text, expected) -> None:
    assert deobfuscate(text) == expected


def test_decode_cfemail() -> None:
    assert decode_cfemail("42322b36212a022e27262527302e2320316c2b2d") == "pitch@ledgerlabs.io"
    assert decode_cfemail("zz") is None
    assert decode_cfemail("42") is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://twitter.com/growthnotes", "https://twitter.com/growthnotes"),
        ("https://www.x.com/Brand/status/123", "https://x.com/brand"),
        ("https://m.facebook.com/brandpage/?ref=bookmarks", "https://facebook.com/brandpage"),
        ("https://www.linkedin.com/company/acme/about/", "https://linkedin.com/company/acme"),
        ("https://linkedin.com/in/jane-doe", "https://linkedin.com/in/jane-doe"),
        ("https://www.youtube.com/channel/UC123/videos", "https://youtube.com/channel/UC123"),
        ("https://www.reddit.com/r/SEO/", "https://reddit.com/r/seo"),
        ("https://www.facebook.com/sharer/sharer.php?u=x", None),
        ("https://twitter.com/intent/tweet?text=x", None),
        ("https://www.linkedin.com/shareArticle?url=x", None),
        ("https://pinterest.com/pin/create/button/?url=x", None),
        ("https://www.youtube.com/watch?v=abc", None),
        ("https://linkedin.com/feed/", None),
        ("https://twitter.com/", None),
        ("https://example.com/twitter", None),
    ],
)
def test_social(url, expected) -> None:
    assert _social(url) == expected


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Editor: Jane Smith", ["Jane Smith"]),
        ("Managing Editor - Raj K. Patel", ["Raj K. Patel"]),
        ("Our editor, Tom Hardy, reads every pitch.", ["Tom Hardy"]),
        ("Laura Chen, Senior Editor", ["Laura Chen"]),
        ("Editor-in-Chief is Ana María López", ["Ana María López"]),
        ("Editor: jane smith", []),  # names must be capitalised
        ("Editor: Jane Smith reviews all drafts", ["Jane Smith"]),
        ("Editor's Pick: Best Tools", []),
        ("Editorial Guidelines Team", []),
        ("Contact our Editorial Team for questions.", []),
    ],
)
def test_editor_names(text, names) -> None:
    found = extract_contacts("site.com", {"guidelines": ("https://site.com/g/", f"<p>{text}</p>")})
    assert [c.value for c in found if c.type == ContactType.EDITOR] == names


def test_editor_only_from_guidelines_or_contact() -> None:
    page = "<p>Editor: Jane Smith</p>"
    found = extract_contacts(
        "site.com",
        {"about": ("https://site.com/about/", page), "home": ("https://site.com/", page)},
    )
    assert found == []


def test_login_and_newsletter_forms_are_not_contact_forms() -> None:
    page = (
        '<form action="/login"><input name="u"><input type="password" name="p"></form>'
        '<form action="/subscribe"><input type="email" name="email"></form>'
        '<form role="search"><textarea name="q"></textarea></form>'
    )
    found = extract_contacts("site.com", {"contact": ("https://site.com/contact/", page)})
    assert [c for c in found if c.type == ContactType.FORM] == []


def test_things_that_only_look_like_emails() -> None:
    page = """<p>Contact us by email: logo@2x.png icon@3x.examplesite.com example@example.com
    you@company.com pixel@tracking.mailchimp.com 9f86d081884c7d659a2feaa0c55ad015@examplesite.com
    abc123def4567890@o12345.ingest.sentry.io u003einfo@examplesite.com
    editor [at] examplesite [dot] com, sales(at)examplesite(dot)com</p>
    <a href="mailto:?subject=Look at this">share</a>"""
    found = extract_contacts("examplesite.com", {"contact": ("https://examplesite.com/c", page)})
    assert sorted(c.value for c in found) == [
        "editor@examplesite.com",
        "info@examplesite.com",
        "sales@examplesite.com",
    ]


def test_facebook_profile_keeps_its_id() -> None:
    page = """<a href="https://www.facebook.com/profile.php?id=61550000000001&ref=x">f</a>
    <a href="https://www.facebook.com/profile.php">useless</a>"""
    found = extract_contacts("examplesite.com", {"home": ("https://examplesite.com/", page)})
    assert [c.value for c in found] == ["https://facebook.com/profile.php?id=61550000000001"]


def test_personal_accounts_of_the_staff_are_not_collected() -> None:
    about = """<p>Our team</p><a href="https://twitter.com/jane_writes">Jane</a>
    <a href="https://www.linkedin.com/in/john-smith">John</a>
    <a href="https://twitter.com/examplesitedotcom">Follow us</a>"""
    found = extract_contacts("examplesite.com", {"about": ("https://examplesite.com/about", about)})
    assert [c.value for c in found] == ["https://twitter.com/examplesitedotcom"]


def test_one_profile_written_two_ways_is_one_contact() -> None:
    page = """<a href="https://instagram.com/SDIdivers">a</a><a href="https://instagram.com/sdidivers">b</a>
    <a href="https://www.youtube.com/channel/UCaBcD">c</a>"""
    found = extract_contacts("examplesite.com", {"home": ("https://examplesite.com/", page)})
    assert [c.value for c in found] == [
        "https://instagram.com/sdidivers",
        "https://youtube.com/channel/UCaBcD",
    ]
