"""Per-domain lock: the same site is never crawled by two workers at once.

A Redis key set with NX + a short expiry, released only by the holder (token check in Lua,
via redis-py's Lock). While the holder is alive a background thread keeps renewing it, so:

- a slow site never loses its lock;
- when a worker is killed, the lock disappears within ``queue.lock_ttl`` seconds, and a
  missing lock proves that nobody is working on the site any more.
"""

from __future__ import annotations

import contextlib
import threading
import time

import structlog
from redis import Redis
from redis.exceptions import LockError, RedisError

log = structlog.get_logger(__name__)

LOCK_PREFIX = "prospector:lock:"


class DomainLock:
    def __init__(self, conn: Redis, domain: str, ttl_seconds: float) -> None:
        self.domain = domain
        self.ttl = ttl_seconds
        self._lock = conn.lock(
            LOCK_PREFIX + domain, timeout=ttl_seconds, blocking=False, thread_local=False
        )
        self.acquired = False
        self._stop = threading.Event()
        self._renewed = time.monotonic()
        self._gone = False
        self._thread: threading.Thread | None = None

    def acquire(self, wait: float = 0) -> bool:
        """Take the lock, waiting up to ``wait`` seconds for a holder to finish or expire."""
        self.acquired = bool(self._lock.acquire(blocking=wait > 0, blocking_timeout=wait or None))
        self._renewed = time.monotonic()
        return self.acquired

    @property
    def lost(self) -> bool:
        """Somebody else may work on the site by now: Redis was away for longer than the lock
        lasts, or it lost the lock."""
        return self._gone or time.monotonic() - self._renewed > self.ttl

    def keep_alive(self) -> None:
        """Renew the lock every third of its lifetime until :meth:`release`."""
        self._thread = threading.Thread(target=self._renew, name="domain-lock", daemon=True)
        self._thread.start()

    def _renew(self) -> None:
        while not self._stop.wait(self.ttl / 3):
            asked = time.monotonic()
            try:
                self._lock.reacquire()
                self._renewed = asked
            except LockError:
                self._gone = True
                log.error("lock.lost", locked_domain=self.domain)
                return
            except RedisError as exc:  # short outage: try again at the next tick
                log.warning("lock.renew_failed", error=type(exc).__name__)

    def release(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if not self.acquired:
            return
        # LockError: expired already (Redis outage); nothing to release
        with contextlib.suppress(LockError):
            self._lock.release()
        self.acquired = False

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def is_locked(conn: Redis, domain: str) -> bool:
    return bool(conn.exists(LOCK_PREFIX + domain))


def lock_ms_left(conn: Redis, domain: str) -> int:
    """Milliseconds until the lock expires; 0 if nobody holds it."""
    return max(0, conn.pttl(LOCK_PREFIX + domain))
