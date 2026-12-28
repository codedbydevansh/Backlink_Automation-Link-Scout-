"""The Alembic migration must build exactly the schema the models describe."""

import subprocess
import sys
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from typer.testing import CliRunner

from prospector.cli import app
from prospector.storage import migrate
from prospector.storage.db import make_engine
from prospector.storage.models import Base

EXPECTED_TABLES = {
    "websites",
    "numbers_requests",
    "site_numbers",
    "guest_post_pages",
    "link_policies",
    "contacts",
    "sample_articles",
    "crawl_log",
    "search_queries",
    "crawl_runs",
    "run_items",
    "dead_letters",
    "audit_log",
    "app_settings",
    "saved_views",
    "worker_heartbeats",
    "alembic_version",
}


def _url(tmp_path: Path) -> str:
    return f"sqlite:///{(tmp_path / 'm.db').as_posix()}"


def test_upgrade_matches_models(tmp_path: Path) -> None:
    url = _url(tmp_path)
    migrate.upgrade(url)
    engine = make_engine(url)
    try:
        assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES
        with engine.connect() as conn:
            ctx = MigrationContext.configure(conn, opts={"compare_type": True})
            diff = compare_metadata(ctx, Base.metadata)
        assert diff == [], f"models and migrations differ: {diff}"
    finally:
        engine.dispose()


def test_downgrade_and_reupgrade(tmp_path: Path) -> None:
    url = _url(tmp_path)
    migrate.upgrade(url)
    migrate.downgrade(url, "base")
    engine = make_engine(url)
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    engine.dispose()
    migrate.upgrade(url)  # idempotent path back up


def test_the_marketplace_upgrade_keeps_every_site(tmp_path: Path) -> None:
    url = _url(tmp_path)
    migrate.upgrade(url, "0008")
    engine = make_engine(url)
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO websites (domain, status, first_seen, excluded) "
                "VALUES ('old.com', 'crawled', '2026-12-01 10:00:00', true)"
            )
        )
    migrate.upgrade(url)
    with engine.begin() as c:
        row = c.execute(
            text("SELECT domain, excluded, category, category_by_hand, shortlisted FROM websites")
        ).one()
    engine.dispose()
    assert (row[0], bool(row[1]), row[2], bool(row[3]), bool(row[4])) == (
        "old.com", True, None, False, False,
    )  # fmt: skip


def test_init_db_command(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", _url(tmp_path))
    runner = CliRunner()
    for _ in range(2):  # running twice is safe
        result = runner.invoke(app, ["init-db"])
        assert result.exit_code == 0, result.output
        assert "up to date" in result.output


def test_init_db_unreachable_database_fails_clearly(tmp_path: Path, monkeypatch) -> None:
    missing_dir = (tmp_path / "no" / "such" / "dir" / "x.db").as_posix()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{missing_dir}")
    result = CliRunner().invoke(app, ["init-db"])
    assert result.exit_code == 2
    assert "Cannot connect to the database" in result.output
    assert "Traceback" not in result.output


def test_init_db_without_database_url_fails_clearly() -> None:
    result = CliRunner().invoke(app, ["init-db"])
    assert result.exit_code == 2
    assert "database_url" in result.output


def test_two_upgrades_at_the_same_moment(database_url: str) -> None:
    """init-db and the dashboard both upgrade when they start."""
    if database_url.startswith("sqlite"):
        pytest.skip("needs a real PostgreSQL (TEST_DATABASE_URL)")
    code = "import sys; from prospector.storage.migrate import upgrade; upgrade(sys.argv[1])"
    started = [
        subprocess.Popen([sys.executable, "-c", code, database_url], stderr=subprocess.PIPE)
        for _ in range(4)
    ]
    problems = [p.communicate(timeout=60)[1].decode()[-600:] for p in started]
    assert [p.returncode for p in started] == [0, 0, 0, 0], problems
