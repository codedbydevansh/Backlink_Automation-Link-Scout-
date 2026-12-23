"""The real stack in Docker: forking Linux workers, PostgreSQL, Redis. No internet.

    docker compose build app && uv run pytest -m docker -s

A worker is killed (SIGKILL) in the middle of a site; ``run --resume`` must finish the run.
Then crawl_log must show at least 2 s between requests to every host. Takes 2-3 minutes.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from tests.e2e.fake_sites import EXPECTED, host_map

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.docker

GAPS = """
SELECT coalesce(min(gap), 999) FROM (
  SELECT extract(epoch FROM started - lag(started) OVER (PARTITION BY website_id ORDER BY started))
         AS gap
  FROM (SELECT website_id, created_at - make_interval(secs => duration_ms / 1000.0) AS started
        FROM crawl_log WHERE duration_ms IS NOT NULL AND http_status IS NOT NULL) r
) g WHERE gap IS NOT NULL
"""


def compose(*args: str, check: bool = True) -> str:
    env = {**os.environ, "PROSPECTOR_TEST_HOSTS": host_map("sites:8080")}
    cmd = ["docker", "compose", "-f", "docker-compose.test.yml", *args]
    done = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
    if check and done.returncode:
        raise AssertionError(f"{' '.join(args)}\n{done.stdout}\n{done.stderr}")
    return done.stdout


def cli(*args: str) -> str:
    return compose("exec", "-T", "app", "prospector", *args)


def sql(query: str) -> str:
    return compose("exec", "-T", "postgres", "psql", "-U", "test", "-At", "-c", query).strip()


@pytest.fixture(scope="module")
def stack():
    compose("down", "-v")
    compose("up", "-d", "--scale", "worker=3")
    yield
    compose("down", "-v")


def test_killed_worker_resume_and_delays(stack) -> None:
    cli("init-db")
    # seeds only: no search provider is involved
    compose("exec", "-T", "app", "python", "-c", _LOAD_SEEDS)
    cli("run", "--workers", "0")

    # wait until a site is half done, then kill the worker that has it
    victim = domain = ""
    for _ in range(60):
        time.sleep(0.5)
        busy = compose("exec", "-T", "app", "python", "-c", _BUSY_WORKERS)
        busy = {k: v for k, v in json.loads(busy).items() if EXPECTED[v].status == "crawled"}
        if busy:
            victim, domain = next(iter(busy.items()))
            break
    assert victim, "no worker picked up a site"
    subprocess.run(["docker", "kill", victim], check=True, capture_output=True)
    state = f"SELECT state FROM run_items JOIN websites w ON w.id = website_id "\
            f"WHERE w.domain = '{domain}'"  # fmt: skip
    assert sql(state) == "running"  # orphaned

    output = cli("run", "--resume", "--workers", "0", "--wait")
    assert "Resuming run" in output
    assert sql("SELECT status FROM crawl_runs") == "completed"
    assert sql(state) == "done"
    assert int(sql("SELECT max(attempts) FROM run_items i JOIN websites w ON w.id = i.website_id "
                   f"WHERE w.domain = '{domain}'")) >= 2  # fmt: skip

    statuses = dict(r.split("|") for r in sql("SELECT domain, status FROM websites").splitlines())
    assert statuses == {d: want.status for d, want in EXPECTED.items()}
    labels = dict(
        r.split("|")
        for r in sql(
            "SELECT domain, final_label FROM websites w JOIN link_policies p ON p.website_id = w.id"
        ).splitlines()
    )
    assert labels == {d: want.label for d, want in EXPECTED.items() if want.label}

    smallest = float(sql(GAPS))
    print(f"\nkilled {victim} on {domain}; smallest gap between two requests: {smallest:.3f} s")
    assert smallest >= 2.0


_LOAD_SEEDS = """
import asyncio
from prospector.config import load_config, load_settings
from prospector.discovery.providers.base import SearchPage, SearchProvider
from prospector.discovery.seeds import read_seed_csv
from prospector.discovery.service import DiscoveryService
from prospector.storage.db import make_engine, make_session_factory

class NoSearch(SearchProvider):
    name = "none"
    async def search(self, query, page=1):
        return SearchPage()

cfg = load_config()
factory = make_session_factory(make_engine(load_settings().database_url))
service = DiscoveryService(cfg, factory, NoSearch())
report = asyncio.run(service.run(seeds=read_seed_csv(cfg.seed_csv)))
assert report.new_sites == 10, report
"""

# container id (its hostname) -> domain it is crawling
_BUSY_WORKERS = """
import json
from rq import Worker
from prospector.config import load_settings
from prospector.queue.connection import get_redis

out = {}
for w in Worker.all(connection=get_redis(load_settings().redis_url)):
    job = w.get_current_job()
    if job is not None:
        out[w.hostname] = job.args[0]
print(json.dumps(out))
"""
