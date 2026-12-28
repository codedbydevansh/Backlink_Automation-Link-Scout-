"""The real stack in Docker: forking Linux workers, PostgreSQL, Redis. No internet.

    docker compose build app && uv run pytest -m docker -s

A worker is killed (SIGKILL) in the middle of a site; ``run --resume`` must finish the run.
Then crawl_log must show at least 2 s between requests to every host. Takes 2-3 minutes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from tests.e2e.fake_sites import EXPECTED, host_map

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.docker
# another port also means another project, so that the tests can run side by side
PORT = os.environ.get("WAYPOST_TEST_PORT", "8799")
PROJECT = "prospector-test" if PORT == "8799" else f"prospector-test-{PORT}"
DASHBOARD = f"http://127.0.0.1:{PORT}"
RUNNING = ("sites", "cli", "worker", "dashboard")  # and what they need; no scheduler or backup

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
    cmd = ["docker", "compose", "-p", PROJECT, "--env-file", "tests/e2e/docker.env",
           "-f", "docker-compose.yml", "-f", "docker-compose.test.yml", *args]  # fmt: skip
    done = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
    if check and done.returncode:
        raise AssertionError(f"{' '.join(args)}\n{done.stdout}\n{done.stderr}")
    return done.stdout


def cli(*args: str) -> str:
    return compose("exec", "-T", "cli", "prospector", *args)


def sql(query: str) -> str:
    return compose("exec", "-T", "postgres", "psql", "-U", "prospector", "-At", "-c", query).strip()


@pytest.fixture
def stack():
    compose("down", "-v", "-t", "1")
    try:
        compose("up", "-d", "--scale", "worker=3", *RUNNING)
        wait_for_dashboard(60)
        # seeds only: no search provider is involved
        compose("exec", "-T", "cli", "python", "-c", _LOAD_SEEDS)
        yield
    finally:
        compose("down", "-v", "-t", "1")


def api(path: str, body: dict | None = None) -> dict:
    """The dashboard's API, called the way its own page does."""
    headers = {"Origin": DASHBOARD, "X-Waypost": "1", "Content-Type": "application/json"}
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(DASHBOARD + path, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as answer:
        return json.load(answer)


def wait_for_dashboard(seconds: float) -> None:
    """Docker opens the port before the server behind it answers, and drops what comes then."""
    end = time.monotonic() + seconds
    while True:
        try:
            api("/api/session")
            return
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.5)


def wait_for(what: str, check, seconds: float):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(1)
    raise AssertionError(f"not within {seconds:.0f} s: {what}; {json.dumps(api('/api/overview'))}")


def attack(service: str, code: str) -> str:
    return compose("exec", "-T", service, "python", "-c", code).strip()


def test_what_a_captured_worker_could_do(stack) -> None:
    """SEC-03, SEC-04, SEC-05: somebody runs their own code in a worker. What do they get?"""
    seen = json.loads(attack("worker", _LOOK_AROUND))
    assert seen["user"] != 0 and seen["privileges"] == 0
    assert seen["workspace"] == ["config.yaml"]  # not .env, not the project
    assert seen["written"] == ["/tmp"]
    assert seen["secrets"] == ["DATAFORSEO_PASSWORD"]  # its own key, not the login page's
    assert "limit" in seen["memory"] or int(seen["memory"]) == 1 << 30
    # the database: its own tables, not the server
    assert "permission denied" in seen["program"] and "permission denied" in seen["server_file"]
    assert "password authentication failed" in seen["administrator"]
    assert "authenticat" in seen["redis_without_password"].lower()
    assert seen["own_tables"] > 5


def test_a_worker_that_eats_all_memory_ends_alone(stack) -> None:
    worker = compose("ps", "-q", "worker").split()[0]
    hog = "b = []\nwhile True: b.append(bytes(50 << 20).replace(b'\\0', b'x'))"
    done = subprocess.run(["docker", "exec", worker, "python", "-c", hog], capture_output=True)
    assert done.returncode == 137  # killed at its limit
    wait_for("three workers", lambda: len(api("/api/overview")["workers"]) == 3, 40)
    assert sql("SELECT 1") == "1"


@pytest.mark.skipif(not (ROOT / "web" / "node_modules").is_dir(), reason="npm ci in web/ first")
def test_start_pause_resume_stop_in_the_browser(stack) -> None:
    searches = "SELECT count(*) FROM search_queries"
    before = sql(searches)  # loading the seeds asks a stand-in that finds nothing
    npx = shutil.which("npx")
    cmd = [npx, "playwright", "test", "--project=stack"]
    env = {**os.environ, "WAYPOST_STACK_URL": DASHBOARD}
    done = subprocess.run(
        cmd, cwd=ROOT / "web", env=env, capture_output=True, text=True, encoding="utf-8"
    )
    print(done.stdout[-3000:])
    assert done.returncode == 0, done.stdout[-6000:]
    assert sql(searches) == before  # not one search
    # the CLI reports the same numbers as the page
    shown, stats = api("/api/overview"), cli("stats")
    stored = shown["pipeline"]["stored"]
    assert re.search(rf"crawled\s+{stored}\b", stats), stats


def test_replaced_workers_vanish_and_killed_ones_are_shown(stack) -> None:
    def workers() -> list[bool]:
        return sorted(w["online"] for w in api("/api/overview")["workers"])

    wait_for("three workers", lambda: workers() == [True] * 3, 40)
    # an update: every worker gets a new container
    compose("up", "-d", "--scale", "worker=3", "--force-recreate", "--no-deps", "worker")
    wait_for("only the three new ones", lambda: workers() == [True] * 3, 20)
    victim = compose("ps", "-q", "worker").split()[0]
    subprocess.run(["docker", "kill", victim], check=True, capture_output=True)
    wait_for("one offline worker", lambda: workers() == [False, True, True], 90)


def test_all_workers_die_and_the_run_goes_on_later(stack) -> None:
    run_id = api("/api/runs", {"niches": ["web development"], "pages": 0})["run_id"]
    wait_for("a site in work", lambda: api("/api/overview")["run"]["crawling"], 30)
    workers = compose("ps", "-q", "worker").split()
    subprocess.run(["docker", "kill", *workers], check=True, capture_output=True)

    # shown as offline, and the run does not stay "running" for ever
    def noticed() -> dict | None:
        now = api("/api/overview")
        down = now["workers"] and not any(w["online"] for w in now["workers"])
        return now if down and now["run"]["status"] == "failed" else None

    now = wait_for("offline workers and a failed run", noticed, 120)
    assert now["run"]["can_resume"] and "No worker was online" in now["run"]["message"]
    assert any(a["kind"] == "workers" for a in now["attention"])

    compose("up", "-d", "--scale", "worker=3", "worker")
    assert api(f"/api/runs/{run_id}/resume", {})["status"] == "running"
    wait_for("the end", lambda: api("/api/overview")["run"]["status"] == "completed", 150)
    statuses = dict(r.split("|") for r in sql("SELECT domain, status FROM websites").splitlines())
    assert statuses == {d: want.status for d, want in EXPECTED.items()}
    # markup in a real crawled title arrives as text
    site = api("/api/sites?q=dofollow-garden")["rows"][0]["id"]
    titles = [a["title"] for a in api(f"/api/sites/{site}")["articles"]]
    assert titles and all("<script>window.hacked=1</script>" in t for t in titles)


def test_killed_worker_resume_and_delays(stack) -> None:
    cli("run", "--workers", "0")

    # wait until a site is half done, then kill the worker that has it
    victim = domain = ""
    for _ in range(60):
        time.sleep(0.5)
        busy = compose("exec", "-T", "cli", "python", "-c", _BUSY_WORKERS)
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


_LOOK_AROUND = """
import json, os, re, sys
from pathlib import Path
import redis
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

out = {"user": os.getuid(), "workspace": sorted(os.listdir("/workspace")), "written": []}
status = Path("/proc/self/status").read_text()
out["privileges"] = int(re.search(r"CapEff:\\s*(\\w+)", status)[1], 16)
for folder in ("/", "/app", "/etc", "/tmp", "/workspace", "/usr/local/bin"):
    try:
        Path(folder, "x").write_text("x"); out["written"].append(folder)
    except OSError:
        pass
known = ("PASSWORD", "API_KEY", "SERPAPI_KEY", "LOGIN", "WEBHOOK_URL", "DSN")
out["secrets"] = sorted(k for k, v in os.environ.items() if v and k.endswith(known))
limit = Path("/sys/fs/cgroup/memory.max")
out["memory"] = limit.read_text().strip() if limit.exists() else "no limit file"
url = make_url(os.environ["DATABASE_URL"])

def ask(url, query):
    try:
        with create_engine(url).begin() as c:
            return c.execute(text(query)).scalar()
    except Exception as exc:
        return str(exc)[:600]

with create_engine(url).begin() as c:
    c.execute(text("CREATE TEMP TABLE t (x text)"))
out["program"] = ask(url, "CREATE TEMP TABLE t (x text); COPY t FROM PROGRAM 'id'")
out["server_file"] = ask(url, "SELECT pg_read_file('/etc/passwd')")
out["administrator"] = ask(url.set(username="prospector"), "SELECT 1")
out["own_tables"] = ask(url, "SELECT count(*) FROM websites WHERE false") + ask(
    url, "SELECT count(*) FROM pg_tables WHERE tableowner = 'prospector_app'")
try:
    out["redis_without_password"] = str(redis.Redis("redis").ping())
except redis.RedisError as exc:
    out["redis_without_password"] = str(exc)
print(json.dumps(out))
"""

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
from prospector.config import load_settings
from prospector.queue.workers import InProcessWorker
from prospector.queue.connection import get_redis

out = {}
for w in InProcessWorker.all(connection=get_redis(load_settings().redis_url)):
    job = w.get_current_job()
    if job is not None:
        out[w.hostname] = job.args[0]
print(json.dumps(out))
"""
