"""Deployment & reliability: retention purge, scheduler, backup script, Docker/CI files."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import fakeredis
import httpx
import pytest
import respx
import yaml
from typer.testing import CliRunner

from prospector import scheduler as sched
from prospector.cli import app
from prospector.config import KEPT_ELSEWHERE, AppConfig, AppContext, ScheduleConfig
from prospector.storage import migrate
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.repositories import Repos, months_ago

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 3, 31, 12, 0, tzinfo=UTC)

# ------------------------------------------------------------------ retention


@pytest.mark.parametrize(
    ("months", "expected"),
    [
        (0, datetime(2026, 3, 31, 12, tzinfo=UTC)),
        (1, datetime(2026, 2, 28, 12, tzinfo=UTC)),  # clamped to the month's last day
        (3, datetime(2025, 12, 31, 12, tzinfo=UTC)),
        (12, datetime(2025, 3, 31, 12, tzinfo=UTC)),
        (13, datetime(2025, 2, 28, 12, tzinfo=UTC)),
        (25, datetime(2024, 2, 29, 12, tzinfo=UTC)),  # leap year
    ],
)
def test_months_ago(months, expected) -> None:
    assert months_ago(months, NOW) == expected


def test_months_ago_rejects_negative() -> None:
    with pytest.raises(ValueError):
        months_ago(-1, NOW)


def test_purge_old_contacts(repos: Repos) -> None:
    wid = repos.websites.upsert("site.com")
    old, recent = NOW - timedelta(days=400), NOW - timedelta(days=10)
    repos.contacts.upsert(wid, "email", "old@site.com", "https://site.com/c/", found_at=old)
    repos.contacts.upsert(wid, "email", "new@site.com", "https://site.com/c/", found_at=recent)
    cutoff = months_ago(12, NOW)
    assert repos.contacts.count_older_than(cutoff) == 1
    assert repos.contacts.purge_older_than(cutoff) == 1
    assert [c.value for c in repos.contacts.for_site(wid)] == ["new@site.com"]


def test_refound_contact_is_kept(repos: Repos) -> None:
    wid = repos.websites.upsert("site.com")
    repos.contacts.upsert(
        wid, "email", "a@site.com", "https://site.com/c/", found_at=NOW - timedelta(400)
    )
    repos.contacts.upsert(wid, "email", "a@site.com", "https://site.com/c/")  # crawled again
    assert repos.contacts.purge_older_than(months_ago(12)) == 0


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch) -> str:
    url = f"sqlite:///{(tmp_path / 'd.db').as_posix()}"
    migrate.upgrade(url)
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"niches": ["seo"], "footprints": ["write for us"]}), encoding="utf-8"
    )
    monkeypatch.setenv("DATABASE_URL", url)
    return url


def _invoke(*args: str):
    return CliRunner().invoke(app, list(args), env={"COLUMNS": "200"})


def test_cli_purge_old_contacts(cli_env) -> None:
    with session_scope(make_session_factory(make_engine(cli_env))) as s:
        repos = Repos(s)
        wid = repos.websites.upsert("site.com")
        old = datetime.now(UTC) - timedelta(days=800)
        repos.contacts.upsert(wid, "email", "old@site.com", "https://site.com/c/", found_at=old)
        repos.contacts.upsert(wid, "email", "new@site.com", "https://site.com/c/")

    dry = _invoke("purge-old-contacts", "--months", "24", "--dry-run")
    assert dry.exit_code == 0 and "Would delete 1 contact(s)" in dry.output
    real = _invoke("purge-old-contacts", "--months", "24")
    assert real.exit_code == 0 and "Deleted 1 contact(s)" in real.output
    again = _invoke("purge-old-contacts", "--months", "24")
    assert "Deleted 0 contact(s)" in again.output
    assert _invoke("purge-old-contacts", "--months", "0").exit_code == 2


# ------------------------------------------------------------------ scheduler


@pytest.mark.parametrize("bad", ["2:0:0", "24:00", "12:60", "noon", ""])
def test_parse_hhmm_rejects(bad) -> None:
    with pytest.raises(ValueError):
        sched.parse_hhmm(bad)


def test_schedule_config_validation() -> None:
    assert ScheduleConfig(run_at="23:59").run_at == "23:59"
    with pytest.raises(ValueError):
        ScheduleConfig(run_at="25:00")


@pytest.mark.parametrize(
    ("now", "run_at", "expected"),
    [
        (datetime(2026, 1, 1, 1, 0, tzinfo=UTC), "02:00", datetime(2026, 1, 1, 2, 0, tzinfo=UTC)),
        (datetime(2026, 1, 1, 2, 0, tzinfo=UTC), "02:00", datetime(2026, 1, 2, 2, 0, tzinfo=UTC)),
        (
            datetime(2026, 12, 31, 23, 0, tzinfo=UTC),
            "00:30",
            datetime(2027, 1, 1, 0, 30, tzinfo=UTC),
        ),
    ],
)
def test_next_run_time(now, run_at, expected) -> None:
    assert sched.next_run_time(now, run_at) == expected


def test_run_steps_continue_after_failure() -> None:
    order = []

    def boom() -> str:
        order.append("discover")
        raise RuntimeError("SerpAPI down")

    report = sched.run_steps(
        [("purge", lambda: order.append("purge") or "0"), ("discover", boom),
         ("crawl", lambda: order.append("crawl") or "queued 3")],
        now=lambda: NOW,
    )  # fmt: skip
    assert order == ["purge", "discover", "crawl"]  # crawl still ran
    assert not report.ok
    assert [s.ok for s in report.steps] == [True, False, True]
    assert "discover: FAILED - RuntimeError: SerpAPI down" in report.message()


@respx.mock
def test_notify_only_on_failure() -> None:
    hook = "https://discord.com/api/webhooks/1/x"
    route = respx.post(hook).mock(return_value=httpx.Response(204))
    good = sched.DailyReport(NOW, [sched.StepResult("crawl", True, "ok")])
    bad = sched.DailyReport(NOW, [sched.StepResult("crawl", False, "Redis down")])
    sched.notify(good, hook)
    sched.notify(bad, None)
    assert route.call_count == 0
    sched.notify(bad, hook)
    assert route.call_count == 1


def test_run_forever_waits_for_run_at() -> None:
    clock = [datetime(2026, 1, 1, 1, 0, tzinfo=UTC)]
    ran: list[datetime] = []

    def sleep(seconds: float) -> None:
        assert seconds <= 300  # wakes up at least every 5 minutes
        clock[0] += timedelta(seconds=seconds)

    sched.run_forever(lambda: ran.append(clock[0]), "02:00", now=lambda: clock[0], sleep=sleep,
                      max_cycles=2)  # fmt: skip
    assert ran == [datetime(2026, 1, 1, 2, 0, tzinfo=UTC), datetime(2026, 1, 2, 2, 0, tzinfo=UTC)]


def test_schedule_is_off_by_default_and_follows_settings() -> None:
    assert ScheduleConfig().enabled is False
    clock = [datetime(2026, 1, 1, 1, 0, tzinfo=UTC)]
    ran: list[datetime] = []

    def run_at() -> str | None:
        """Switched on at 05:00 for 06:00."""
        return "06:00" if clock[0].hour >= 5 else None

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    sched.run_forever(lambda: ran.append(clock[0]), run_at, now=lambda: clock[0], sleep=sleep,
                      max_cycles=1)  # fmt: skip
    assert ran == [datetime(2026, 1, 1, 6, 0, tzinfo=UTC)]


@pytest.fixture
def fake_redis(monkeypatch):
    conn = fakeredis.FakeStrictRedis(server=fakeredis.FakeServer())
    conn.close = lambda: None  # shared between the scheduler's connections
    monkeypatch.setattr("prospector.queue.connection.get_redis", lambda *a, **k: conn)
    return conn


def test_daily_steps_purge_and_run(cli_env, fake_redis) -> None:
    with session_scope(make_session_factory(make_engine(cli_env))) as s:
        repos = Repos(s)
        for d in ("a.com", "b.com"):
            repos.websites.upsert(d, status="new")
        wid = repos.websites.get("a.com").id
        old = datetime.now(UTC) - timedelta(days=500)
        repos.contacts.upsert(wid, "email", "x@a.com", "https://a.com/", found_at=old)

    steps = sched.daily_steps(AppContext())
    assert [name for name, _ in steps] == ["purge-contacts", "purge-pages", "run"]
    report = sched.run_steps(steps)
    assert report.ok, report.message()
    detail = {s.name: s.detail for s in report.steps}
    assert detail["purge-contacts"] == "deleted 1 contact(s) older than 12 months"
    assert detail["run"].startswith("started run ")
    assert "no search (SERPAPI_KEY is not set" in detail["run"]  # so nothing is paid for
    assert fake_redis.llen("rq:queue:prospector-default") == 2

    # next day, the first run is still open -> no second run
    report2 = sched.run_steps(sched.daily_steps(AppContext()))
    assert report2.ok and "still open; nothing started" in report2.steps[-1].detail


def test_daily_steps_respect_config(cli_env, fake_redis, tmp_path) -> None:
    cfg = {"niches": ["seo"], "footprints": ["x"],
           "schedule": {"discover": False, "purge_contacts_months": None,
                        "keep_pages_days": None}}  # fmt: skip
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert [n for n, _ in sched.daily_steps(AppContext())] == ["run"]


def test_cli_scheduler_once(cli_env, fake_redis) -> None:
    result = _invoke("scheduler", "--once")
    assert result.exit_code == 0, result.output
    assert "Prospector daily job" in result.output and "- run: ok" in result.output


def test_cli_scheduler_once_reports_failure(cli_env, monkeypatch) -> None:
    def no_redis(*_a, **_k):
        raise ConnectionError("redis down")

    monkeypatch.setattr("prospector.queue.connection.get_redis", no_redis)
    result = _invoke("scheduler", "--once")
    assert result.exit_code == 1
    assert "- run: FAILED - ConnectionError: redis down" in result.output


# ---------------------------------------------------------------- backup.sh

SH = shutil.which("sh")


def _fake_bin(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _run_backup(tmp_path: Path, *, dump_ok: bool = True, retention: str = "14"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    # fake pg_dump: write the --file argument; fake pg_restore --list: check it exists
    find_file = 'for a; do case "$a" in --file=*) f="${a#--file=}";; esac; done\n'
    write = 'echo PGDMP > "$f"' if dump_ok else 'echo "connection refused" >&2; exit 1'
    _fake_bin(bin_dir, "pg_dump", find_file + write)
    _fake_bin(bin_dir, "pg_restore", '[ -s "$2" ]')
    env = {
        **os.environ,
        "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ['PATH']}",
        "BACKUP_DIR": (tmp_path / "backups").as_posix(),
        "BACKUP_RETENTION_DAYS": retention,
        "PGDATABASE": "prospector",
    }
    script = (ROOT / "scripts" / "backup.sh").as_posix()
    return subprocess.run([SH, script], env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_backup_writes_verified_dump_and_applies_retention(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    old = backups / "prospector-20200101-000000.dump"
    recent = backups / "prospector-20991231-000000.dump"  # future name: sorts last = newest
    old.write_text("x")
    recent.write_text("x")
    month_ago = time.time() - 30 * 86400
    os.utime(old, (month_ago, month_ago))
    os.utime(recent, (month_ago, month_ago))  # old by mtime, but the newest by name

    result = _run_backup(tmp_path)
    assert result.returncode == 0, result.stderr
    dumps = sorted(p.name for p in backups.glob("prospector-*.dump"))
    assert old.name not in dumps  # older than 14 days: deleted
    assert recent.name in dumps  # the newest dump is always kept
    assert len(dumps) == 2  # + today's
    assert not list(backups.glob(".*partial"))
    assert "backup: wrote" in result.stdout and "deleted" in result.stdout


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_backup_failure_leaves_no_partial_file(tmp_path: Path) -> None:
    result = _run_backup(tmp_path, dump_ok=False)
    assert result.returncode != 0
    assert list((tmp_path / "backups").iterdir()) == []


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_backup_rejects_bad_retention(tmp_path: Path) -> None:
    result = _run_backup(tmp_path, retention="ten")
    assert result.returncode == 2 and "whole number" in result.stderr


# --------------------------------------------------------- docker / compose / CI


def test_dockerfile_is_safe() -> None:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stages = [line.split()[-1] for line in text.splitlines() if line.startswith("FROM ")]
    assert stages == ["base", "web", "builder", "builder-browser", "runtime", "playwright", "app"]
    assert stages[-1] == "app"  # default target
    assert "npm ci" in text  # exactly the locked frontend packages
    assert text.count("USER app") == 2  # both runnable targets drop root
    assert "uv sync --frozen --no-dev" in text  # reproducible, no dev tools
    assert "COPY . " not in text and ".env" not in text.replace(".env.example", "")
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert {".env", ".git", ".venv", "config.yaml", "service_account*.json"} <= set(ignore)


def test_compose_services() -> None:
    data = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = data["services"]
    assert set(services) == {
        "postgres", "db-setup", "redis", "migrate", "app", "dashboard", "worker", "scheduler",
        "cli", "backup",
    }  # fmt: skip
    assert services["worker"]["command"] == ["worker"]
    assert services["scheduler"]["command"] == ["scheduler"]
    assert services["migrate"]["command"] == ["init-db"]
    for name in ("app", "dashboard", "worker", "scheduler"):
        deps = services[name]["depends_on"]
        assert deps["migrate"]["condition"] == "service_completed_successfully"
    # nothing published beyond localhost
    for svc in services.values():
        for port in svc.get("ports", []):
            assert port.startswith("127.0.0.1:"), port
    # without a login, the dashboard may only be there because its port is a local one
    flagged = [n for n, s in services.items()
               if "DASHBOARD_PUBLISHED_LOCALLY" in (s.get("environment") or {})]  # fmt: skip
    assert flagged == ["dashboard"] and len(services["dashboard"]["ports"]) == 1
    assert services["backup"]["entrypoint"] == ["sh", "/scripts/backup-cron.sh"]
    # the dashboard never gets a search login, only the word that stands for one
    for name in ("SERPAPI_KEY", "DATAFORSEO_LOGIN", "DATAFORSEO_PASSWORD"):
        assert services["dashboard"]["environment"][name] == f"${{{name}:+{KEPT_ELSEWHERE}}}"


def test_ci_workflow() -> None:
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    test_steps = " ".join(str(s.get("run", "")) for s in wf["jobs"]["test"]["steps"])
    assert "ruff check" in test_steps and "uv run pytest" in test_steps
    assert "uv sync --frozen" in test_steps
    docker = wf["jobs"]["docker"]
    assert docker["if"].startswith("github.ref == 'refs/heads/main'")
    assert docker["needs"] == ["test", "web"]
    assert all(s.get("with", {}).get("push", False) is False for s in docker["steps"])
    assert wf["permissions"] == {"contents": "read"}


def test_example_config_has_schedule() -> None:
    from prospector.config import load_config

    cfg = load_config(ROOT / "config.example.yaml")
    assert (cfg.schedule.run_at, cfg.schedule.purge_contacts_months) == ("02:00", 12)
    with pytest.raises(ValueError, match="HH:MM"):
        AppConfig.model_validate({"niches": ["x"], "footprints": ["y"],
                                  "schedule": {"run_at": "7pm"}})  # fmt: skip
