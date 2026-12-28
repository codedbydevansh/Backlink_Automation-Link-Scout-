"""Redis connection, the three priority queues and the only kind of job we run.

RQ by itself unpacks jobs with pickle and calls whatever function they name, so everyone who
can write to Redis could run any program in a worker. ``SafeJob`` holds plain JSON and names
one of our own functions. Never use RQ's own ``Job`` or ``Queue`` elsewhere."""

from __future__ import annotations

from redis import Redis
from rq import Queue
from rq.exceptions import DeserializationError
from rq.job import Job
from rq.serializers import JSONSerializer

HIGH, DEFAULT, LOW = "prospector-high", "prospector-default", "prospector-low"
QUEUE_NAMES: tuple[str, ...] = (HIGH, DEFAULT, LOW)  # workers drain them in this order
DEFAULT_PRIORITY = 5

JOB_FUNCTIONS = frozenset(
    {
        "prospector.queue.jobs.process_domain",
        "prospector.queue.discovery_job.run_discovery",
        "prospector.queue.discovery_job.feed_run",
        "prospector.queue.numbers_job.fetch_numbers",
    }
)
CALLBACKS = frozenset({"prospector.queue.jobs.on_job_failure"})


class SafeJob(Job):
    def __init__(self, id=None, connection=None, serializer=None) -> None:
        super().__init__(id, connection, JSONSerializer)  # whatever the caller asked for

    def _deserialize_data(self) -> None:
        super()._deserialize_data()
        if self._func_name not in JOB_FUNCTIONS or self._instance is not None:
            name = str(self._func_name)[:100]
            self._func_name = self._instance = None
            self._args, self._kwargs = (), {}
            raise DeserializationError(f"not a job of ours: {name}")

    @property
    def func(self):
        if self.func_name not in JOB_FUNCTIONS:
            raise DeserializationError("not a job of ours")
        return super().func

    def restore(self, raw_data) -> None:
        super().restore(raw_data)
        for kind in ("success", "failure", "stopped"):
            if getattr(self, f"_{kind}_callback_name", None) not in CALLBACKS:
                setattr(self, f"_{kind}_callback_name", None)
        self.webhooks = []  # we have none; the worker would send any request they describe


GOODBYE_FOR = 2 * 3600  # seconds; longer than a missing worker is remembered


def goodbye_key(worker_name: str) -> str:
    """Set by a worker that was stopped or replaced on purpose. A killed one cannot do that."""
    return f"prospector:worker-left:{worker_name}"


def get_redis(url: str) -> Redis:
    """RQ stores compressed payloads, so responses must stay as bytes."""
    return Redis.from_url(url, decode_responses=False)


def queue_name_for_priority(priority: int) -> str:
    """0-9 scale: 7+ high, 4-6 default, 0-3 low."""
    if priority >= 7:
        return HIGH
    if priority <= 3:
        return LOW
    return DEFAULT


def get_queue(conn: Redis, name: str) -> Queue:
    return Queue(name, connection=conn, job_class=SafeJob)


def get_queues(conn: Redis) -> list[Queue]:
    return [get_queue(conn, name) for name in QUEUE_NAMES]
