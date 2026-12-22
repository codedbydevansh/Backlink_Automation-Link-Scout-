"""Public, site-level contact details. Every value keeps the URL it was found on.

- emails: mailto links, visible text, obfuscated forms ("name [at] site [dot] com",
  "name(at)site(dot)com"), Cloudflare-protected addresses;
- contact form: the URL of the page holding it (detected only, NEVER submitted);
- social profiles: the site's own accounts (share buttons are ignored);
- editor: only when a name is explicitly listed on the guidelines or contact page.

Emails on another domain are dropped unless they are clearly the site's contact address
(on the contact/guidelines page, next to words like "contact us" / "send your pitch").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

from prospector.crawler.html import safe_urljoin, soup_of, visible_text
from prospector.domain_utils import try_normalise_domain
from prospector.extractors.text import text_sentences
from prospector.storage.models import ContactType

MAX_SOCIALS = 12

# --------------------------------------------------------------------- emails

_LOCAL = r"[a-z0-9][a-z0-9._%+-]{0,63}"
_HOST = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}"
EMAIL_RE = re.compile(rf"(?<![\w.+-])({_LOCAL}@{_HOST})(?![\w-])", re.I)

_AT = r"\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}|<\s*at\s*>|\[@\]|\(@\)|\s+at\s+)\s*"
_DOT = r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|<\s*dot\s*>|\[\.\]|\(\.\)|\s+dot\s+)\s*"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
OBFUSCATED_RE = re.compile(
    rf"(?<![\w.])(?P<local>[a-z0-9][a-z0-9._+-]{{0,63}}){_AT}"
    rf"(?P<host>{_LABEL}(?:(?:{_DOT}|\.){_LABEL})*(?:{_DOT}|\.)(?P<tld>[a-z]{{2,24}}))(?![\w])",
    re.I,
)
_DOT_SPLIT = re.compile(_DOT, re.I)
_BAD_TLD = {"png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js", "ico", "bmp", "tif"}
# "\u003einfo@site.com" / "%20info@site.com" left over from escaped markup
_ESCAPE_PREFIX = re.compile(r"^(?:u00[0-9a-f]{2}|%[0-9a-f]{2})+", re.I)
_TRACKING_LOCAL = re.compile(
    r"^([0-9a-f]{16,}|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|"
    r"pixel|track(ing|er)?|beacon|open|click)$",
    re.I,
)
_TRACKING_HOST = re.compile(
    r"^(track(ing|er)?|pixel|click|open|beacon|bounces?|email-?track\w*)\d*\.", re.I
)
_IMAGE_SCALE_HOST = re.compile(r"^\d+(\.\d+)?x\.", re.I)  # icon@2x.site.com
_JUNK_LOCAL = re.compile(
    r"^(no-?reply|do-?not-?reply|mailer-daemon|postmaster|bounce|example|test|user|"
    r"your-?\.?_?(name|email|mail|address)|you|name|email|username|someone|john\.?doe|jane\.?doe)$",
    re.I,
)
_JUNK_HOST = re.compile(
    r"(^|\.)(example\.(com|org|net)|domain\.com|email\.com|yourdomain\.com|yoursite\.com|"
    r"yourcompany\.com|"
    r"sentry\.io|sentry-next\.wixpress\.com|wixpress\.com|wix\.com|w3\.org|schema\.org|"
    r"godaddy\.com|cloudflare\.com)$",
    re.I,
)
_CONTACT_CUE = re.compile(
    r"\b(contact|email|e-mail|mail|reach|write to|send|pitch|submit|submission|enquir|"
    r"inquir|questions?|editor|editorial|get in touch)\b",
    re.I,
)
_LOGIN_FORM = re.compile(r"\b(login|log-in|signin|sign-in|register|checkout|cart|search)\b", re.I)
_FORM_HOSTS = (
    "docs.google.com/forms",
    "forms.gle",
    "typeform.com",
    "jotform.com",
    "tally.so",
    "airtable.com/shr",
    "forms.office.com",
    "hsforms.com",
    "wufoo.com",
    "cognitoforms.com",
    "formstack.com",
)

# -------------------------------------------------------------------- socials

_SOCIAL_HOSTS = {
    "twitter.com": "twitter",
    "x.com": "twitter",
    "facebook.com": "facebook",
    "fb.com": "facebook",
    "linkedin.com": "linkedin",
    "instagram.com": "instagram",
    "youtube.com": "youtube",
    "pinterest.com": "pinterest",
    "tiktok.com": "tiktok",
    "threads.net": "threads",
    "reddit.com": "reddit",
    "medium.com": "medium",
    "github.com": "github",
    "t.me": "telegram",
    "bsky.app": "bluesky",
}
_SHARE_PATH = re.compile(
    r"^/(sharer|share|intent|home\?status|shareArticle|pin/create|submit|dialog|plugins|"
    r"login|signup|hashtag|search|watch|embed|p/|reel|status|posts?/|groups?/|events?/|"
    r"feed|explore|help|legal|policies|privacy|terms|about)",
    re.I,
)

# --------------------------------------------------------------------- editor

# Names stay case-sensitive (capitalised words, accents allowed); roles do not.
_WORD = r"[A-ZÀ-ÖØ-Þ][\w'’-]+"
_NAME = rf"(?P<name>{_WORD}(?:\s+[A-Z]\.)?(?:\s+{_WORD}){{1,3}})"
_EDITOR_ROLE = (
    r"(?i:editor[- ]in[- ]chief|managing editor|senior editor|content editor|"
    r"editorial (?:manager|director|lead)|content (?:manager|lead)|chief editor|editor)"
)
_EDITOR_PATTERNS = [
    re.compile(rf"\b{_EDITOR_ROLE}\s*(?::|-|–|—|(?i:is))\s*{_NAME}"),
    re.compile(rf"\b(?i:our|the)\s+{_EDITOR_ROLE},?\s+{_NAME}"),
    re.compile(rf"{_NAME}\s*(?:,|-|–|—|\()\s*(?:(?i:our|the)\s+)?{_EDITOR_ROLE}\b"),
]
_NOT_A_NAME = re.compile(
    r"\b(guidelines?|team|policy|policies|desk|board|pick|picks|note|notes|guest|post|posts|"
    r"submission|submissions|content|contact|us|our|the|editorial|editor|blog|page|form|email|"
    r"write|privacy|terms|home|about|news|staff|department|inbox|address)\b",
    re.I,
)


@dataclass(frozen=True)
class FoundContact:
    type: ContactType
    value: str
    source_url: str


# ------------------------------------------------------------------- helpers


def _same_site(email: str, domain: str) -> bool:
    host = email.rsplit("@", 1)[-1]
    return try_normalise_domain(host) == domain


def _valid_email(email: str) -> bool:
    local, _, host = email.rpartition("@")
    tld = host.rsplit(".", 1)[-1].lower()
    if not local or tld in _BAD_TLD or _JUNK_LOCAL.match(local) or _JUNK_HOST.search(host):
        return False
    if _TRACKING_LOCAL.match(local) or _TRACKING_HOST.match(host) or _IMAGE_SCALE_HOST.match(host):
        return False
    return try_normalise_domain(host) is not None


def decode_cfemail(hex_string: str) -> str | None:
    """Cloudflare email protection: first byte is the XOR key."""
    try:
        data = bytes.fromhex(hex_string)
    except ValueError:
        return None
    if len(data) < 2:
        return None
    key = data[0]
    try:
        return bytes(b ^ key for b in data[1:]).decode("utf-8")
    except UnicodeDecodeError:
        return None


def deobfuscate(text: str) -> list[str]:
    """Emails written as ``name [at] site [dot] com`` and friends."""
    out = []
    for m in OBFUSCATED_RE.finditer(text):
        raw = m.group(0)
        bracketed = re.search(r"[\[\(\{<]", raw)
        # "meet us at example.com" is prose; "john at site dot com" is an address
        if not bracketed and not re.search(r"\sdot\s", raw, re.I):
            continue
        host = _DOT_SPLIT.sub(".", m.group("host"))
        out.append(f"{m.group('local')}@{host}".lower())
    return out


def _emails_with_context(soup: BeautifulSoup) -> list[tuple[str, str, bool]]:
    """(email, surrounding text, from_mailto) in page order."""
    found: list[tuple[str, str, bool]] = []
    for tag in soup.find_all(attrs={"data-cfemail": True}):
        email = decode_cfemail(tag["data-cfemail"])
        if email:
            parent = tag.find_parent(["p", "li", "div", "td"]) or tag
            found.append((email, parent.get_text(" ", strip=True), False))
            tag.replace_with(email)
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.lower().startswith("mailto:"):
            address = unquote(href[7:].split("?", 1)[0]).split(",")[0].strip()
            parent = a.find_parent(["p", "li", "div", "td"]) or a
            context = f"{parent.get_text(' ', strip=True)} {a.get('title') or ''}"
            found.append((address, context, True))
        elif "/cdn-cgi/l/email-protection#" in href:
            email = decode_cfemail(href.rsplit("#", 1)[-1])
            if email:
                found.append((email, a.get_text(" ", strip=True), True))
    text = visible_text(soup)
    for sentence in text_sentences(text):
        for m in EMAIL_RE.finditer(sentence):
            found.append((m.group(1), sentence, False))
        for email in deobfuscate(sentence):
            found.append((email, sentence, False))
    return found


def _social(url: str) -> str | None:
    """Normalised profile URL, or None for share buttons / non-profile pages."""
    parts = urlsplit(url)
    host = parts.netloc.lower().split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    host = host[2:] if host.startswith(("m.", "mobile.")) and host[2:] in _SOCIAL_HOSTS else host
    platform = _SOCIAL_HOSTS.get(host)
    if platform is None:
        return None
    path = parts.path.rstrip("/")
    if not path or path == "/" or _SHARE_PATH.match(path + "/"):
        return None
    if platform == "linkedin" and not re.match(r"^/(company|in|school|showcase)/[^/]+", path):
        return None
    if platform == "youtube" and not re.match(r"^/(@[^/]+|c/[^/]+|channel/[^/]+|user/[^/]+)", path):
        return None
    if platform == "reddit" and not re.match(r"^/(r|user|u)/[^/]+", path):
        return None
    if platform == "facebook" and path.lower() == "/profile.php":
        profile = re.search(r"(?:^|&)id=(\d+)", parts.query)
        return f"https://{host}/profile.php?id={profile[1]}" if profile else None
    segments = [s for s in path.split("/") if s]
    two_part = platform in {"linkedin", "reddit"} or (
        platform == "youtube" and not segments[0].startswith("@")
    )
    keep = 2 if two_part else 1
    profile = "/".join(segments[:keep])
    # account names ignore case, except YouTube channel ids (/channel/UC...)
    return f"https://{host}/" + (profile if platform == "youtube" else profile.lower())


def _is_brand_profile(profile: str, domain: str) -> bool:
    """The account name and the site's name contain each other: sitepointdotcom, sitepoint.com."""
    brand = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())
    handle = re.sub(r"[^a-z0-9]", "", profile.rstrip("/").rsplit("/", 1)[-1].lower())
    return bool(handle) and (brand in handle or handle in brand)


def _form_on_page(soup: BeautifulSoup) -> bool:
    """A contact-style form: free-text message field, no password, not a search box."""
    for form in soup.find_all("form"):
        attrs = " ".join(
            [form.get("action") or "", form.get("id") or "", " ".join(form.get("class") or [])]
        )
        if form.find("input", attrs={"type": "password"}) or _LOGIN_FORM.search(attrs):
            continue
        if (form.get("role") or "").lower() == "search":
            continue
        if form.find("textarea"):
            return True
    return False


def _embedded_forms(soup: BeautifulSoup, base_url: str) -> list[str]:
    urls = []
    for tag in soup.find_all(["iframe", "a"]):
        src = tag.get("src") or tag.get("href") or ""
        if any(host in src for host in _FORM_HOSTS):
            urls.append(safe_urljoin(base_url, src).split("#")[0])
    return [u for u in urls if u]


def _editor_names(text: str) -> list[str]:
    names: list[str] = []
    for line in text.splitlines():  # per line: "Raj K. Patel" must not be split
        for pattern in _EDITOR_PATTERNS:
            for m in pattern.finditer(line):
                name = " ".join(m.group("name").split())
                words = name.split()
                if _NOT_A_NAME.search(name) or not 2 <= len(words) <= 4:
                    continue
                if name not in names:
                    names.append(name)
    return names


# ---------------------------------------------------------------------- main


def extract_contacts(domain: str, pages: dict[str, tuple[str, str]]) -> list[FoundContact]:
    """``pages``: role -> (final_url, html) for home / guidelines / contact / about.

    Article pages are deliberately not passed in: their emails and socials belong to
    authors, not to the site.
    """
    results: list[FoundContact] = []
    seen: set[tuple[ContactType, str]] = set()

    def add(kind: ContactType, value: str, source_url: str) -> None:
        key = (kind, value.lower() if kind == ContactType.EMAIL else value)
        if key not in seen:
            seen.add(key)
            results.append(FoundContact(kind, value, source_url))

    order = ["contact", "guidelines", "about", "home"]
    for role in sorted(pages, key=lambda r: order.index(r) if r in order else len(order)):
        url, html = pages[role]
        soup = soup_of(html)
        explicit_page = role in ("contact", "guidelines")

        for email, context, from_mailto in _emails_with_context(soup_of(html)):
            email = _ESCAPE_PREFIX.sub("", email.strip()).strip(".").lower()
            if not EMAIL_RE.fullmatch(email) or not _valid_email(email):
                continue
            if not _same_site(email, domain):
                clearly_contact = explicit_page and _CONTACT_CUE.search(context)
                if not (clearly_contact or (from_mailto and explicit_page)):
                    continue
            add(ContactType.EMAIL, email, url)

        if role == "contact" and _form_on_page(soup):
            add(ContactType.FORM, url, url)
        if explicit_page:
            for form_url in _embedded_forms(soup, url):
                add(ContactType.FORM, form_url, url)

        links = (safe_urljoin(url, a["href"]) for a in soup.find_all("a", href=True))
        for profile in filter(None, map(_social, links)):
            if sum(c.type == ContactType.SOCIAL for c in results) >= MAX_SOCIALS:
                break
            # an about page also links the staff's own accounts: those are not the site's
            if role != "about" or _is_brand_profile(profile, domain):
                add(ContactType.SOCIAL, profile, url)

        if explicit_page:
            for name in _editor_names(visible_text(soup_of(html))):
                add(ContactType.EDITOR, name, url)

    return results
