"""PRIV-01: personal data goes away by itself, whether or not the daily run is switched on."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from prospector import scheduler as sched
from prospector.cli import app
from prospector.config import ScheduleConfig
from prospector.storage import migrate
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.models import CrawlRun
from prospector.storage.repositories import Repos

DAY = 86400


def page_copy(folder: Path, run: str, days_old: float) -> Path:
    site = folder / run / "site.com"
    site.mkdir(parents=True)
    (site / "01-contact.html").write_text("jane@site.com", encoding="utf-8")
    then = time.time() - days_old * DAY
    for path in (site, site.parent):
        os.utime(path, (then, then))
    return site.parent


def test_old_page_copies_are_deleted(tmp_path) -> None:
    old, new = page_copy(tmp_path, "old", 31), page_copy(tmp_path, "new", 29)
    (tmp_path / "note.txt").write_text("not a run", encoding="utf-8")
    assert sched.purge_pages(tmp_path, 30) == 1
    assert not old.exists() and new.exists() and (tmp_path / "note.txt").exists()
    assert sched.purge_pages(tmp_path / "missing", 30) == 0


def test_a_run_that_goes_on_is_not_old(tmp_path) -> None:
    run = page_copy(tmp_path, "long", 40)
    (run / "other.com").mkdir()  # a site crawled today
    old = time.time() - 40 * DAY
    os.utime(run, (old, old))
    assert sched.purge_pages(tmp_path, 30) == 0


def test_a_link_is_not_followed(tmp_path) -> None:
    outside = page_copy(tmp_path / "outside", "keep", 99)
    pages = tmp_path / "pages"
    pages.mkdir()
    try:
        (pages / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this Windows user may not create links")
    assert sched.purge_pages(pages, 30) == 0 and outside.exists()


@pytest.fixture
def env(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'd.db').as_posix()}"
    migrate.upgrade(url)
    config = {"niches": ["seo"], "footprints": ["write for us"]}  # the daily run is off
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("PROSPECTOR_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("PROSPECTOR_DATA_DIR", str(tmp_path / "data"))
    return make_session_factory(make_engine(url))


def test_the_scheduler_cleans_up_although_the_daily_run_is_off(env, tmp_path, monkeypatch) -> None:
    assert ScheduleConfig().enabled is False
    with session_scope(env) as s:
        repos = Repos(s)
        site = repos.websites.upsert("site.com", status="new")
        old = datetime.now(UTC) - timedelta(days=500)
        repos.contacts.upsert(site, "email", "jane@site.com", "https://site.com/", found_at=old)
    copies = page_copy(tmp_path / "data" / "pages", "old", 90)

    def one_day(job, run_at) -> None:
        assert run_at() == "02:00"  # it wakes up although no run is planned
        job()

    monkeypatch.setattr(sched, "run_forever", one_day)
    result = CliRunner().invoke(app, ["scheduler"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert result.output.count("purge-contacts: ok") == 2  # at the start, then every day
    assert not copies.exists()
    with session_scope(env) as s:
        assert Repos(s).contacts.for_site(site) == []
        assert s.query(CrawlRun).count() == 0  # and no run was started
