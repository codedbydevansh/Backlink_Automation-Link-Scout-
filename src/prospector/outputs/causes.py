"""Turn a stored error or skip reason into a cause people can group and act on."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Cause:
    key: str
    label: str
    temporary: bool  # worth trying again later


_CAUSES: list[tuple[re.Pattern[str], Cause]] = [
    (re.compile(p, re.I), Cause(key, label, temporary))
    for p, key, label, temporary in (
        (r"terms of service forbid", "terms", "Terms forbid automated access", False),
        (r"terms of service could not", "terms_unread", "Terms could not be checked", False),
        (r"robots\.txt disallows", "robots", "robots.txt does not allow it", False),
        (r"crawl-delay", "crawl_delay", "Asks for a very long delay", False),
        (r"refused us|HTTP 40[13]\b", "refused", "Site refused us", False),
        (r"redirects to another site", "moved", "Moved to another site", False),
        (r"non-public address", "private", "Not a public address", False),
        (r"HTTP 4(04|10)\b", "gone", "Page is gone", False),
        (r"HTTP 429", "rate_limited", "Too many requests", True),
        (r"HTTP 5\d\d", "server_error", "Server error", True),
        (r"cannot resolve", "dns", "Address not found", True),
        (r"timeout|timed out", "timeout", "No answer in time", True),
        (r"unreachable|connect|network", "connection", "Could not connect", True),
    )
]
OTHER = Cause("other", "Other problem", True)


def cause_of(text: str | None, *, temporary: bool | None = None) -> Cause:
    for pattern, cause in _CAUSES:
        if text and pattern.search(text):
            return cause
    return OTHER if temporary is None else Cause("other", OTHER.label, temporary)
