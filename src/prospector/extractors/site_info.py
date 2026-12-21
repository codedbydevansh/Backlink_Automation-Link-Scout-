"""Site-level facts: name, language, and country (only when the site states it)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup
from langdetect import DetectorFactory, LangDetectException, detect

from prospector.crawler.html import soup_of, visible_text
from prospector.extractors.countries import canonical_country, find_countries
from prospector.extractors.text import json_ld, ld_types, meta_content, text_sentences

DetectorFactory.seed = 0  # langdetect is random by default; make it repeatable

MIN_TEXT_FOR_DETECTION = 200
_TITLE_SEPARATORS = re.compile(r"\s+[|–—·•:»]\s+|\s+-\s+")
_LANG_CODE = re.compile(r"^[a-z]{2,3}$")
# "based in Pune, India" / "headquartered in London, UK" / "a UK-based agency"
_STATED_LOCATION = re.compile(
    r"\b(based|headquartered|located|registered|incorporated|operating|operate|"
    r"founded|situated|offices?)\s+(in|out of|at)\b(?P<rest>[^.;\n]{0,80})",
    re.I,
)
_X_BASED = re.compile(r"\b(?P<country>[A-Z][\w.]*(?:\s[A-Z][\w.]*){0,2})-based\b")
_ADDRESS_LINE = re.compile(r"^\s*(address|office|headquarters|hq|location)\s*:", re.I)


@dataclass(frozen=True)
class SiteInfo:
    site_name: str | None = None
    language: str | None = None
    language_source: str | None = None  # "html-lang" / "meta" / "detected"
    country: str | None = None
    country_evidence: str | None = None


# ---------------------------------------------------------------------- name


def _name_from_title(title: str, domain: str) -> str | None:
    parts = [p.strip() for p in _TITLE_SEPARATORS.split(title) if p.strip()]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    label = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())
    for part in parts:  # the part that matches the domain is the brand
        squashed = re.sub(r"[^a-z0-9]", "", part.lower())
        if squashed and (squashed in label or label in squashed):
            return part
    return parts[0]  # homepages usually read "Brand | tagline"


def site_name(soup: BeautifulSoup, domain: str) -> str | None:
    name = meta_content(soup, "og:site_name", "application-name", "apple-mobile-web-app-title")
    if name:
        return name[:300]
    for obj in json_ld(soup):
        if ld_types(obj) & {"WebSite", "Organization", "NewsMediaOrganization", "Blog"}:
            value = obj.get("name")
            if isinstance(value, str) and value.strip():
                return " ".join(value.split())[:300]
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    return (_name_from_title(title, domain) or None) if title else None


# ------------------------------------------------------------------ language


def _primary_subtag(value: str | None) -> str | None:
    if not value:
        return None
    code = value.strip().replace("_", "-").split("-")[0].lower()
    return code if _LANG_CODE.match(code) else None


def language(soup: BeautifulSoup, text: str, header: str | None = None) -> tuple[str | None, str]:
    """(ISO 639 code, source). html lang first, then Content-Language, then langdetect."""
    html_tag = soup.find("html")
    code = _primary_subtag(html_tag.get("lang") if html_tag else None) or _primary_subtag(
        html_tag.get("xml:lang") if html_tag else None
    )
    if code:
        return code, "html-lang"
    meta = soup.find("meta", attrs={"http-equiv": re.compile("^content-language$", re.I)})
    code = _primary_subtag(meta.get("content") if meta else None) or _primary_subtag(
        (header or "").split(",")[0]
    )
    if code:
        return code, "meta"
    if len(text) >= MIN_TEXT_FOR_DETECTION:
        try:
            return _primary_subtag(detect(text)), "detected"
        except LangDetectException:
            pass
    return None, "none"


# ------------------------------------------------------------------- country


def _country_from_json_ld(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    for obj in json_ld(soup):
        if not ld_types(obj) & {"Organization", "LocalBusiness", "Corporation", "Person"} and (
            "address" not in obj
        ):
            continue
        address = obj.get("address")
        for addr in address if isinstance(address, list) else [address]:
            if not isinstance(addr, dict):
                continue
            raw = addr.get("addressCountry")
            if isinstance(raw, dict):
                raw = raw.get("name")
            if isinstance(raw, str) and (country := canonical_country(raw)):
                return country, f"schema.org addressCountry: {raw}"
    return None, None


def stated_country(texts: list[str]) -> tuple[str | None, str | None]:
    """A country the site says it is in, with the sentence that says so."""
    for text in texts:
        for line in text.splitlines():
            if _ADDRESS_LINE.match(line):
                found = find_countries(line)
                if found:
                    return found[-1], line.strip()[:300]
        for sentence in text_sentences(text):
            for m in _STATED_LOCATION.finditer(sentence):
                found = find_countries(m.group("rest"))
                if found:
                    return found[0], sentence[:300]
            for m in _X_BASED.finditer(sentence):
                words = m.group("country").split()  # "A UK-based" -> try "A UK", "UK"
                for i in range(len(words)):
                    if country := canonical_country(" ".join(words[i:])):
                        return country, sentence[:300]
    return None, None


# ---------------------------------------------------------------------- main


def extract_site_info(
    domain: str,
    home_html: str,
    *,
    other_pages: list[str] | None = None,
    content_language: str | None = None,
) -> SiteInfo:
    """``other_pages``: HTML of the about/contact pages (where a location is usually stated)."""
    soup = soup_of(home_html)
    name = site_name(soup, domain)
    home_text = visible_text(soup_of(home_html))
    lang, lang_source = language(soup, home_text, content_language)

    country, evidence = _country_from_json_ld(soup)
    texts = []
    for page in other_pages or []:
        page_soup = soup_of(page)
        if country is None:
            country, evidence = _country_from_json_ld(page_soup)
        texts.append(visible_text(page_soup))
    if country is None:
        country, evidence = stated_country([*texts, home_text])

    return SiteInfo(
        site_name=name,
        language=lang,
        language_source=lang_source if lang else None,
        country=country,
        country_evidence=evidence,
    )
