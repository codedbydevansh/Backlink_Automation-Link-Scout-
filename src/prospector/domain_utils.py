"""Domain and URL normalisation.

Every domain stored in the database goes through :func:`normalise_domain`, so the
``websites.domain`` UNIQUE constraint really means "one row per site".
"""

from __future__ import annotations

import contextlib
import ipaddress
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import idna
import tldextract

# Offline extractor: uses the Public Suffix List snapshot bundled with tldextract,
# never downloads at runtime. Private suffixes are included so that e.g.
# ``foo.blogspot.com`` is treated as its own site rather than as ``blogspot.com``.
_EXTRACT = tldextract.TLDExtract(
    suffix_list_urls=(),
    cache_dir=None,
    include_psl_private_domains=True,
)

_TRACKING_PARAMS = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref_src")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_NON_WEB_SCHEMES = ("javascript:", "mailto:", "tel:", "data:", "sms:", "file:", "about:")


class InvalidDomainError(ValueError):
    """Raised when a string cannot be turned into a registrable domain."""


def _split(url: str) -> tuple[str, str]:
    """Return (scheme, netloc-less host) for a possibly scheme-less URL."""
    raw = url.strip()
    if not raw:
        raise InvalidDomainError("empty URL")
    if raw.startswith("//"):
        raw = "http:" + raw
    elif "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        host = parts.hostname  # lowercased, without userinfo/port/brackets
    except ValueError as exc:  # e.g. "https://[your-site]/"
        raise InvalidDomainError(f"malformed URL: {url!r}") from exc
    if not host:
        raise InvalidDomainError(f"no host in URL: {url!r}")
    return parts.scheme.lower(), host.rstrip(".")


def _to_ascii(host: str) -> str:
    """Convert an IDN host to its punycode (ASCII) form."""
    try:
        if not host.isascii():  # the current standard: "straße.de" is not "strasse.de"
            with contextlib.suppress(idna.IDNAError):  # emoji and other old names
                return idna.encode(host, uts46=True, transitional=False).decode("ascii")
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise InvalidDomainError(f"invalid internationalised domain: {host!r}") from exc


def normalise_domain(url: str) -> str:
    """Return the registered domain of ``url``, lowercased and in ASCII (punycode).

    Strips scheme, credentials, ``www.``/any subdomain, port, path, query and trailing
    slash. ``https://WWW.Site.co.in/blog/`` -> ``site.co.in``.

    Raises :class:`InvalidDomainError` for empty input, IP addresses, ``localhost``
    and hosts without a public suffix.
    """
    _, host = _split(url)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise InvalidDomainError(f"IP addresses are not sites: {host!r}")

    ascii_host = _to_ascii(host)
    result = _EXTRACT(ascii_host)
    if not result.suffix or not result.domain:
        raise InvalidDomainError(f"no registrable domain in {url!r}")
    return result.top_domain_under_public_suffix


def try_normalise_domain(url: str) -> str | None:
    """Like :func:`normalise_domain` but returns ``None`` instead of raising."""
    try:
        return normalise_domain(url)
    except InvalidDomainError:
        return None


def normalise_url(url: str) -> str:
    """Canonical form of a page URL, for de-duplication.

    Lowercases scheme and host, converts IDN hosts to punycode, drops the default port,
    the fragment and tracking parameters (``utm_*``, ``fbclid``, ...). Keeps the path
    (trailing slash removed except for the root) and remaining query parameters.
    """
    raw = url.strip()
    if raw.lower().startswith(_NON_WEB_SCHEMES):
        raise InvalidDomainError(f"not a web URL: {url!r}")
    if raw.startswith("//"):
        raw = "https:" + raw
    elif "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise InvalidDomainError(f"malformed URL: {url!r}") from exc
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise InvalidDomainError(f"unsupported URL scheme: {url!r}")
    if not parts.hostname:
        raise InvalidDomainError(f"no host in URL: {url!r}")
    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidDomainError(f"invalid port in URL: {url!r}") from exc
    host = _to_ascii(parts.hostname.rstrip("."))
    netloc = host
    if port and port != _DEFAULT_PORTS[scheme]:
        netloc = f"{host}:{port}"
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"
    query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith(_TRACKING_PARAMS)
        ]
    )
    return urlunsplit((scheme, netloc, path, query, ""))


def is_same_site(url: str, domain: str) -> bool:
    """True if ``url`` belongs to the registered domain ``domain`` (any subdomain)."""
    found = try_normalise_domain(url)
    return found is not None and found == try_normalise_domain(domain)
