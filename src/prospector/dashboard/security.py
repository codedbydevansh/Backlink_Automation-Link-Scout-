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
import math
import secrets
import time
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from prospector.config import ConfigError

CLIENT_HEADER = "x-waypost"
COOKIE = "waypost_session"
SESSION_SECONDS = 7 * 24 * 3600
MAX_SESSIONS = 100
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
    """Who is signed in. Kept here and not only in the cookie, so that signing out ends the
    session everywhere. A restart signs everybody out."""

    def __init__(self, password: str | None, clock: Callable[[], float] = time.time) -> None:
        self.password = password
        self._clock = clock
        self._open: dict[str, float] = {}  # hash of the cookie -> end

    @property
    def required(self) -> bool:
        return bool(self.password)

    @staticmethod
    def _key(cookie: str) -> str:
        return hashlib.sha256(cookie.encode()).hexdigest()

    def login(self, password: str) -> str | None:
        given, real = password.encode(), (self.password or "").encode()
        if not real or not hmac.compare_digest(given, real):
            return None
        now = self._clock()
        self._open = {k: end for k, end in self._open.items() if end > now}
        if len(self._open) >= MAX_SESSIONS:
            del self._open[min(self._open, key=self._open.__getitem__)]
        cookie = secrets.token_urlsafe(32)
        self._open[self._key(cookie)] = now + SESSION_SECONDS
        return cookie

    def logout(self, cookie: str | None) -> None:
        self._open.pop(self._key(cookie or ""), None)

    def valid(self, cookie: str | None) -> bool:
        if not self.required:
            return True
        return self._open.get(self._key(cookie or ""), 0) > self._clock()


class LoginLimit:
    """Slows down guessing: after 5 wrong passwords each further one doubles the wait, up to a
    minute. For everybody together: behind Docker all visitors have the same address."""

    FREE = 5
    LONGEST = 60

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._wrong = 0
        self._until = 0.0

    def wait(self) -> int:
        """Seconds until the next try is allowed."""
        return max(0, math.ceil(self._until - self._clock()))

    def failed(self) -> None:
        self._wrong += 1
        if self._wrong >= self.FREE:
            pause = min(self.LONGEST, 2 ** (self._wrong - self.FREE))
            self._until = self._clock() + pause

    def succeeded(self) -> None:
        self._wrong, self._until = 0, 0.0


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
