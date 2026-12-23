"""SEC-03: whoever can write to Redis must not be able to run code in our workers."""

from __future__ import annotations

import json
import pickle
import re
import zlib
from pathlib import Path

import pytest
from rq.job import Job

from prospector.queue.connection import HIGH, SafeJob
from prospector.queue.control import sync_workers
from prospector.queue.workers import make_worker
from prospector.storage.db import make_session_factory

SRC = Path(__file__).resolve().parents[2] / "src" / "prospector"


class Evil:
    """Runs a function while it is being unpacked."""

    def __init__(self, target: Path) -> None:
        self.target = target

    def __reduce__(self):
        return Path.touch, (self.target,)


def push(conn, data: bytes, **fields) -> None:
    now = "2026-12-24T00:00:00.000000Z"
    conn.hset(
        "rq:job:evil",
        mapping={
            "data": zlib.compress(data), "status": "queued", "origin": HIGH, "created_at": now,
            "enqueued_at": now, "timeout": 60, **fields,
        },
    )  # fmt: skip
    conn.sadd("rq:queues", f"rq:queue:{HIGH}")
    conn.lpush(f"rq:queue:{HIGH}", "evil")


def work(conn) -> None:
    make_worker(conn, simple=True).work(burst=True, with_scheduler=False, logging_level="CRITICAL")


def call(name: str, *args) -> bytes:
    return json.dumps([name, None, args, {}]).encode()


@pytest.fixture
def mark(tmp_path) -> Path:
    return tmp_path / "taken-over"


@pytest.mark.parametrize("place", ["data", "meta", "result"])
def test_pickled_code_is_never_unpacked(conn, mark, place) -> None:
    evil = pickle.dumps(("os.getcwd", None, Evil(mark), {}) if place == "data" else Evil(mark))
    if place == "data":
        push(conn, evil)
    else:
        push(conn, call("os.getcwd"), **{place: evil})
    work(conn)
    assert not mark.exists()
    assert conn.llen(f"rq:queue:{HIGH}") == 0  # the worker went on, it did not die of it


@pytest.mark.parametrize("name", ["os.mkdir", "subprocess.check_call", "builtins.exec",
                                  "prospector.queue.jobs.os.mkdir"])  # fmt: skip
def test_only_our_own_functions_run(conn, mark, name) -> None:
    push(conn, call(name, str(mark)))
    work(conn)
    assert not mark.exists()
    assert "not a job of ours" in SafeJob.fetch("evil", connection=conn).latest_result().exc_string


def test_no_method_of_a_stored_object(conn) -> None:
    push(conn, json.dumps(["format", "{0.__class__}", ["x"], {}]).encode())
    work(conn)
    assert SafeJob.fetch("evil", connection=conn).get_status() == "failed"


@pytest.mark.parametrize("kind", ["success", "failure", "stopped"])
def test_only_our_own_callbacks_run(conn, kind) -> None:
    push(conn, call("os.getcwd"), **{f"{kind}_callback_name": "os.system"})
    job = SafeJob.fetch("evil", connection=conn)
    assert getattr(job, f"{kind}_callback") is None


def test_no_web_requests_on_behalf_of_a_job(conn) -> None:
    hook = [{"url": "http://169.254.169.254/", "job_status": "failed", "method": "GET",
             "headers": None, "timeout": 5}]  # fmt: skip
    push(conn, call("os.getcwd"), webhooks=json.dumps(hook))
    assert Job.fetch("evil", connection=conn).webhooks  # the library would send it
    assert SafeJob.fetch("evil", connection=conn).webhooks == []


def test_the_dashboard_does_not_unpack_the_job_of_a_worker(conn, engine, mark) -> None:
    worker = make_worker(conn, simple=True)
    worker.register_birth()
    push(conn, pickle.dumps(("x", None, Evil(mark), {})), meta=pickle.dumps(Evil(mark)))
    conn.hset(worker.key, "current_job", "evil")
    rows = sync_workers(make_session_factory(engine), conn)
    assert not mark.exists()
    assert rows[0]["name"] == worker.name and rows[0]["domain"] is None


def test_everything_uses_the_safe_job() -> None:
    """The library's own classes unpack anything unless told otherwise in every single call."""
    risky = re.compile(
        r"(?<![A-Za-z])(Job\.fetch|Queue\(|Worker\.(all|find_by_key))"
        r"|import pickle|pickle\.|get_current_job\("
    )
    found = [
        f"{path.relative_to(SRC)}: {line.strip()}"
        for path in SRC.rglob("*.py")
        for line in path.read_text(encoding="utf-8").splitlines()
        if risky.search(line)
    ]
    allowed = (
        "return Queue(name, connection=conn, job_class=SafeJob)",
        "for w in InProcessWorker.all(connection=conn):",  # its job class is SafeJob
        "job = w.get_current_job()",
        "job = get_current_job()",  # the one that is running, already checked
        "asyncio.Queue()",
        "class ReviewQueue(BaseModel):",
    )
    assert [f for f in found if not any(a in f for a in allowed)] == []
