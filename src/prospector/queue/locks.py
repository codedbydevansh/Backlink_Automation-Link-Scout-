"""Per-domain lock: the same site is never crawled by two workers at once.

A Redis key set with NX + expiry, released only by the holder (token check in Lua, via
redis-py's Lock). The expiry protects against a worker that dies while holding it.
"""

from __future__ import annotations

import contextlib

from redis import Redis
from redis.exceptions import LockError

LOCK_PREFIX = "prospector:lock:"


class DomainLock:
    def __init__(self, conn: Redis, domain: str, ttl_seconds: int) -> None:
        self.domain = domain
        self._lock = conn.lock(
            LOCK_PREFIX + domain, timeout=ttl_seconds, blocking=False, thread_local=False
        )
        self.acquired = False

    def acquire(self) -> bool:
        self.acquired = bool(self._lock.acquire(blocking=False))
        return self.acquired

    def release(self) -> None:
        if not self.acquired:
            return
        # LockError: expired already (job ran longer than the TTL); nothing to release
        with contextlib.suppress(LockError):
            self._lock.release()
        self.acquired = False

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def is_locked(conn: Redis, domain: str) -> bool:
    return bool(conn.exists(LOCK_PREFIX + domain))
