"""Sentry error reporting, only when SENTRY_DSN is set.

No personal data is sent (send_default_pii=False) and local variables are not attached,
so the SerpAPI key or contact email held in a variable never leaves the machine.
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
        send_default_pii=False,
        include_local_variables=False,
        max_breadcrumbs=50,
        traces_sample_rate=0.0,
        before_send=_scrub,
    )
    return True


def init_from_settings(settings: Any) -> bool:
    dsn = settings.sentry_dsn.get_secret_value() if settings.sentry_dsn else None
    return init_sentry(dsn)
