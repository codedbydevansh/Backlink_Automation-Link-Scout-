"""Redis connection and the three priority queues."""

from __future__ import annotations

from redis import Redis
from rq import Queue

HIGH, DEFAULT, LOW = "prospector-high", "prospector-default", "prospector-low"
QUEUE_NAMES: tuple[str, ...] = (HIGH, DEFAULT, LOW)  # workers drain them in this order
DEFAULT_PRIORITY = 5


def get_redis(url: str) -> Redis:
    """RQ stores pickled payloads, so responses must stay as bytes."""
    return Redis.from_url(url, decode_responses=False)


def queue_name_for_priority(priority: int) -> str:
    """0-9 scale: 7+ high, 4-6 default, 0-3 low."""
    if priority >= 7:
        return HIGH
    if priority <= 3:
        return LOW
    return DEFAULT


def get_queues(conn: Redis) -> list[Queue]:
    return [Queue(name, connection=conn) for name in QUEUE_NAMES]
