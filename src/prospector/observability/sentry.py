"""Sentry error reporting, only when SENTRY_DSN is set.

No personal data is sent: user info, cookies, headers, bodies, URL query strings and local
variables are switched off, so the SerpAPI key (a query parameter) or the contact email
(in the User-Agent) never leaves the machine.
"""

from __future__ import annotations

import os
from typing import Any

from prospector import __version__

_SECRET_WORDS = ("key", "token", "secret", "password", "dsn", "authorization", "cookie")


def _scrub(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any] | None:
    """Drop secret-looking values from extra/contexts/request headers before sending."""

    def clean(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {
                k: ("***" if any(w in str(k).lower() for w in _SECRET_WORDS) else clean(v))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [clean(v) for v in obj]
        return obj

    for section in ("extra", "contexts", "request", "tags"):
        if section in event:
            event[section] = clean(event[section])
    return event


DATA_COLLECTION: dict[str, Any] = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "off"}, "response": {"mode": "off"}},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "database_query_data": False,
    "queues": False,
    "stack_frame_variables": False,
}


def _scrub_breadcrumb(crumb: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    """Keep only host and path of requested URLs: the query string can hold the API key."""
    data = crumb.get("data")
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k not in ("http.query", "http.fragment")}
        if isinstance(data.get("url"), str):
            data["url"] = data["url"].split("?", 1)[0]
        crumb["data"] = data
    return crumb


def init_sentry(dsn: str | None, *, environment: str | None = None, sdk: Any = None) -> bool:
    """Returns True when Sentry was initialised."""
    if not dsn:
        return False
    if sdk is None:
        import sentry_sdk as sdk
    sdk.init(
        dsn=dsn,
        environment=environment or os.environ.get("PROSPECTOR_ENV", "production"),
        release=f"backlink-prospector@{__version__}",
        data_collection=DATA_COLLECTION,
        max_breadcrumbs=50,
        traces_sample_rate=0.0,
        before_send=_scrub,
        before_breadcrumb=_scrub_breadcrumb,
    )
    return True


def init_from_settings(settings: Any) -> bool:
    dsn = settings.sentry_dsn.get_secret_value() if settings.sentry_dsn else None
    return init_sentry(dsn)
