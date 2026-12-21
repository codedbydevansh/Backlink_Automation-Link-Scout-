"""Country names (and common aliases) -> canonical English name.

Used only to recognise a country the site *states* ("based in Pune, India",
schema.org addressCountry). Never guessed from the TLD, IP or language.
"""

from __future__ import annotations

import re

_NAMES = """
Afghanistan; Albania; Algeria; Andorra; Angola; Antigua and Barbuda; Argentina; Armenia;
Australia; Austria; Azerbaijan; Bahamas; Bahrain; Bangladesh; Barbados; Belarus; Belgium;
Belize; Benin; Bhutan; Bolivia; Bosnia and Herzegovina; Botswana; Brazil; Brunei; Bulgaria;
Burkina Faso; Burundi; Cambodia; Cameroon; Canada; Cape Verde; Central African Republic;
Chad; Chile; China; Colombia; Comoros; Costa Rica; Croatia; Cuba; Cyprus; Czechia;
Democratic Republic of the Congo; Denmark; Djibouti; Dominica; Dominican Republic; Ecuador;
Egypt; El Salvador; Equatorial Guinea; Eritrea; Estonia; Eswatini; Ethiopia; Fiji; Finland;
France; Gabon; Gambia; Georgia; Germany; Ghana; Greece; Grenada; Guatemala; Guinea;
Guinea-Bissau; Guyana; Haiti; Honduras; Hong Kong; Hungary; Iceland; India; Indonesia; Iran;
Iraq; Ireland; Israel; Italy; Ivory Coast; Jamaica; Japan; Jordan; Kazakhstan; Kenya;
Kiribati; Kosovo; Kuwait; Kyrgyzstan; Laos; Latvia; Lebanon; Lesotho; Liberia; Libya;
Liechtenstein; Lithuania; Luxembourg; Madagascar; Malawi; Malaysia; Maldives; Mali; Malta;
Marshall Islands; Mauritania; Mauritius; Mexico; Micronesia; Moldova; Monaco; Mongolia;
Montenegro; Morocco; Mozambique; Myanmar; Namibia; Nauru; Nepal; Netherlands; New Zealand;
Nicaragua; Niger; Nigeria; North Korea; North Macedonia; Norway; Oman; Pakistan; Palau;
Palestine; Panama; Papua New Guinea; Paraguay; Peru; Philippines; Poland; Portugal;
Puerto Rico; Qatar; Republic of the Congo; Romania; Russia; Rwanda; Saint Kitts and Nevis;
Saint Lucia; Saint Vincent and the Grenadines; Samoa; San Marino; Sao Tome and Principe;
Saudi Arabia; Senegal; Serbia; Seychelles; Sierra Leone; Singapore; Slovakia; Slovenia;
Solomon Islands; Somalia; South Africa; South Korea; South Sudan; Spain; Sri Lanka; Sudan;
Suriname; Sweden; Switzerland; Syria; Taiwan; Tajikistan; Tanzania; Thailand; Timor-Leste;
Togo; Tonga; Trinidad and Tobago; Tunisia; Turkey; Turkmenistan; Tuvalu; Uganda; Ukraine;
United Arab Emirates; United Kingdom; United States; Uruguay; Uzbekistan; Vanuatu;
Vatican City; Venezuela; Vietnam; Yemen; Zambia; Zimbabwe
"""

_ALIASES = {
    "USA": "United States",
    "U.S.A.": "United States",
    "U.S.": "United States",
    "US": "United States",
    "United States of America": "United States",
    "America": "United States",
    "UK": "United Kingdom",
    "U.K.": "United Kingdom",
    "Great Britain": "United Kingdom",
    "Britain": "United Kingdom",
    "England": "United Kingdom",
    "Scotland": "United Kingdom",
    "Wales": "United Kingdom",
    "Northern Ireland": "United Kingdom",
    "UAE": "United Arab Emirates",
    "U.A.E.": "United Arab Emirates",
    "Czech Republic": "Czechia",
    "Holland": "Netherlands",
    "The Netherlands": "Netherlands",
    "Côte d'Ivoire": "Ivory Coast",
    "Cote d'Ivoire": "Ivory Coast",
    "Türkiye": "Turkey",
    "Turkiye": "Turkey",
    "Republic of Korea": "South Korea",
    "Korea": "South Korea",
    "Russian Federation": "Russia",
    "Viet Nam": "Vietnam",
    "Burma": "Myanmar",
    "Swaziland": "Eswatini",
    "Macedonia": "North Macedonia",
    "East Timor": "Timor-Leste",
}

# ISO 3166-1 alpha-2 codes, for schema.org addressCountry values like "IN".
ISO2 = {
    "AE": "United Arab Emirates", "AR": "Argentina", "AT": "Austria", "AU": "Australia",
    "BD": "Bangladesh", "BE": "Belgium", "BG": "Bulgaria", "BR": "Brazil", "CA": "Canada",
    "CH": "Switzerland", "CL": "Chile", "CN": "China", "CO": "Colombia", "CY": "Cyprus",
    "CZ": "Czechia", "DE": "Germany", "DK": "Denmark", "EE": "Estonia", "EG": "Egypt",
    "ES": "Spain", "FI": "Finland", "FR": "France", "GB": "United Kingdom", "GR": "Greece",
    "HK": "Hong Kong", "HR": "Croatia", "HU": "Hungary", "ID": "Indonesia", "IE": "Ireland",
    "IL": "Israel", "IN": "India", "IT": "Italy", "JP": "Japan", "KE": "Kenya",
    "KR": "South Korea", "LK": "Sri Lanka", "LT": "Lithuania", "LU": "Luxembourg",
    "LV": "Latvia", "MA": "Morocco", "MT": "Malta", "MX": "Mexico", "MY": "Malaysia",
    "NG": "Nigeria", "NL": "Netherlands", "NO": "Norway", "NP": "Nepal", "NZ": "New Zealand",
    "PE": "Peru", "PH": "Philippines", "PK": "Pakistan", "PL": "Poland", "PT": "Portugal",
    "QA": "Qatar", "RO": "Romania", "RS": "Serbia", "RU": "Russia", "SA": "Saudi Arabia",
    "SE": "Sweden", "SG": "Singapore", "SI": "Slovenia", "SK": "Slovakia", "TH": "Thailand",
    "TR": "Turkey", "TW": "Taiwan", "UA": "Ukraine", "UK": "United Kingdom",
    "US": "United States", "VN": "Vietnam", "ZA": "South Africa",
}  # fmt: skip

COUNTRIES: dict[str, str] = {
    name.strip(): name.strip() for name in _NAMES.replace("\n", " ").split(";") if name.strip()
}
COUNTRIES.update(_ALIASES)

_CASE_SENSITIVE = {"US", "UK", "UAE", "U.S.", "U.K.", "U.S.A.", "U.A.E.", "America", "Georgia"}
_ci = sorted((n for n in COUNTRIES if n not in _CASE_SENSITIVE), key=len, reverse=True)
_cs = sorted((n for n in COUNTRIES if n in _CASE_SENSITIVE), key=len, reverse=True)
_BOUND_L, _BOUND_R = r"(?<![\w.])", r"(?![\w])"
COUNTRY_RE = re.compile(
    "|".join(
        [f"{_BOUND_L}(?i:{re.escape(n)}){_BOUND_R}" for n in _ci]
        + [f"{_BOUND_L}{re.escape(n)}{_BOUND_R}" for n in _cs]
    )
)
_LOOKUP = {k.lower(): v for k, v in COUNTRIES.items()}


def canonical_country(value: str) -> str | None:
    """'india' / 'IN' / 'U.K.' -> canonical name; None when it isn't a country."""
    value = " ".join(value.split()).strip(" ,.")
    if not value:
        return None
    if len(value) == 2 and value.isalpha():
        return ISO2.get(value.upper())
    found = _LOOKUP.get(value.lower()) or _LOOKUP.get(value.lower().rstrip("."))
    if found:
        return found
    return _LOOKUP.get(value.lower() + ".")


def find_countries(text: str) -> list[str]:
    """Canonical names of countries mentioned in ``text``, in order of appearance."""
    out: list[str] = []
    for m in COUNTRY_RE.finditer(text):
        name = canonical_country(m.group(0))
        if name and name not in out:
            out.append(name)
    return out
