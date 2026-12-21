"""CLI `run`, `retry-failed` with fakeredis patched in (workers=0: enqueue only)."""

from pathlib import Path

import fakeredis
import pytest
import yaml
from typer.testing import CliRunner

from prospector.cli import app
from prospector.queue import connection
from prospector.storage import migrate
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.repositories import Repos


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    db_url = f"sqlite:///{(tmp_path / 'q.db').as_posix()}"
    migrate.upgrade(db_url)
    factory = make_session_factory(make_engine(db_url))
    with session_scope(factory) as s:
        for d in ("one.com", "two.org"):
            Repos(s).websites.upsert(d, status="new")
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"niches": ["seo"], "footprints": ["write for us"]}), encoding="utf-8"
    )
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("USER_AGENT_CONTACT_EMAIL", "ops@example.com")
    fake = fakeredis.FakeStrictRedis(server=fakeredis.FakeServer())
    monkeypatch.setattr(connection, "get_redis", lambda url: fake)
    return fake


def _invoke(*args: str):
    return CliRunner().invoke(app, list(args), env={"COLUMNS": "200"})


def test_run_enqueue_only_then_resume(env) -> None:
    result = _invoke("run", "--workers", "0")
    assert result.exit_code == 0, result.output
    assert "2 site(s), 2 enqueued" in result.output
    assert "running" in result.output

    result = _invoke("run", "--workers", "0")
    assert result.exit_code == 2
    assert "--resume" in result.output

    result = _invoke("run", "--resume", "--workers", "0")
    assert result.exit_code == 0, result.output
    assert "Resuming run" in result.output and "2 already in the queue" in result.output


def test_run_requires_contact_email(env, monkeypatch) -> None:
    monkeypatch.delenv("USER_AGENT_CONTACT_EMAIL")
    result = _invoke("run", "--workers", "0")
    assert result.exit_code == 2
    assert "USER_AGENT_CONTACT_EMAIL" in result.output


def test_retry_failed_empty(env) -> None:
    result = _invoke("retry-failed")
    assert result.exit_code == 0, result.output
    assert "dead-letter queue is empty" in result.output


def test_resume_without_runs(env) -> None:
    result = _invoke("run", "--resume", "--workers", "0")
    assert result.exit_code == 2
    assert "no unfinished run" in result.output


def test_redis_down_is_clear(env, monkeypatch) -> None:
    from redis import Redis

    monkeypatch.setattr(
        connection, "get_redis", lambda url: Redis(port=1, socket_connect_timeout=0.2)
    )
    result = _invoke("run", "--workers", "0")
    assert result.exit_code == 2
    assert "Cannot connect to Redis" in result.output
