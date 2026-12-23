"""Who may talk to the dashboard.

It listens on this computer only. That alone is not enough: any website open in the same
browser could send requests to 127.0.0.1. So every request must name a known ``Host`` (stops
DNS rebinding), and every request that changes something must come from the dashboard's own
``Origin`` and carry a header that a foreign page cannot set without permission.

If another address is configured, a password is required, and the service refuses to start
without one.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from prospector.config import ConfigError

CLIENT_HEADER = "x-waypost"
COOKIE = "waypost_session"
SESSION_SECONDS = 7 * 24 * 3600
SAFE_METHODS = {"GET", "HEAD"}
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
OPEN_PATHS = {"/api/login", "/api/session"}
MAX_BODY = 2 * 1024 * 1024

HEADERS = {
    "content-security-policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
}


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_address(host: str, *, password: str | None, published_locally: bool) -> None:
    """Refuse to start on an address others can reach, unless there is a login."""
    if is_loopback(host) or password or published_locally:
        return
    raise ConfigError(
        f"The dashboard would be reachable from other computers on {host}, without a login. "
        "Set DASHBOARD_PASSWORD in .env, or use 127.0.0.1."
    )


class Sessions:
    """Signed session cookies. A new secret per process: a restart logs everybody out."""

    def __init__(self, password: str | None) -> None:
        self.password = password
        self._secret = secrets.token_bytes(32)

    @property
    def required(self) -> bool:
        return bool(self.password)

    def _sign(self, expires: str) -> str:
        return hmac.new(self._secret, expires.encode(), hashlib.sha256).hexdigest()

    def login(self, password: str) -> str | None:
        given, real = password.encode(), (self.password or "").encode()
        if not real or not hmac.compare_digest(given, real):
            return None
        expires = str(int(time.time()) + SESSION_SECONDS)
        return f"{expires}.{self._sign(expires)}"

    def valid(self, cookie: str | None) -> bool:
        if not self.required:
            return True
        expires, _, signature = (cookie or "").partition(".")
        if not expires.isdigit() or int(expires) < time.time():
            return False
        return hmac.compare_digest(signature, self._sign(expires))


def _host_name(value: str) -> str:
    """``localhost:8700`` -> ``localhost``; keeps the brackets of an IPv6 address."""
    value = value.strip().lower()
    if value.startswith("["):
        return value.split("]", 1)[0] + "]"
    return value.rsplit(":", 1)[0] if ":" in value else value


class Guard:
    """ASGI middleware with the checks above, a body size limit and the security headers."""

    def __init__(self, app: ASGIApp, sessions: Sessions, allowed_hosts: Iterable[str] = ()) -> None:
        self.app = app
        self.sessions = sessions
        self.hosts = LOCAL_HOSTS | {h.strip().lower() for h in allowed_hosts if h.strip()}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        problem = self._problem(scope["method"], scope["path"], headers)
        if problem is not None:
            await _refuse(send, *problem)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                extra = [(k.encode(), v.encode()) for k, v in HEADERS.items()]
                message["headers"] = [*message["headers"], *extra]
            await send(message)

        await self.app(scope, receive, with_headers)

    def _problem(self, method: str, path: str, headers: dict[str, str]) -> tuple[int, str] | None:
        host = headers.get("host", "")
        if _host_name(host) not in self.hosts:
            return 400, "Unknown host name."
        if method not in SAFE_METHODS:
            origin = urlsplit(headers.get("origin", ""))
            if origin.scheme not in ("http", "https") or origin.netloc.lower() != host.lower():
                return 403, "This request did not come from the dashboard."
            if headers.get(CLIENT_HEADER) != "1":
                return 403, "This request did not come from the dashboard."
            length = headers.get("content-length", "0")
            if "transfer-encoding" in headers or not length.isdigit() or int(length) > MAX_BODY:
                return 413, "The request is too large."
        if path.startswith("/api/") and path not in OPEN_PATHS:
            cookies = dict(
                part.strip().split("=", 1)
                for part in headers.get("cookie", "").split(";")
                if "=" in part
            )
            if not self.sessions.valid(cookies.get(COOKIE)):
                return 401, "Please sign in."
        return None


async def _refuse(send: Send, status: int, message: str) -> None:
    body = json.dumps({"detail": message}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
