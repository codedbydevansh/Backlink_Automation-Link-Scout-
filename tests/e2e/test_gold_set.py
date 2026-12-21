"""End-to-end: crawl the hand-labelled gold set for real and check the whole pipeline.

Hits real websites, so it is marked ``e2e`` and excluded from default and CI runs.
Run it on purpose (about 1-2 minutes per site and pass, because of the polite delays):

    uv run pytest -m e2e -s

Needs ``USER_AGENT_CONTACT_EMAIL`` (environment or ``.env``) and rows in
``tests/e2e/gold_set.csv``. No Postgres or Redis needed: a temporary SQLite file built
by the real migrations, fakeredis, and a real RQ worker running the production handler.
Settings come from ``config.yaml`` (else ``config.example.yaml``). The report is printed
and written to ``tests/e2e/report.md``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotenv import dotenv_values

from prospector.config import AppConfig, load_config
from tests.e2e.gold import TARGET_ACCURACY, load_gold_set
from tests.e2e.harness import E2ERun, run_gold_set

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
GOLD_PATH = Path(__file__).with_name("gold_set.csv")
REPORT_PATH = Path(__file__).with_name("report.md")

# Captured at import: the autouse fixture in tests/conftest.py clears these per test.
_ENV = {**dotenv_values(ROOT / ".env"), **os.environ}


def _env(name: str) -> str | None:
    return (_ENV.get(name) or "").strip() or None


def _config() -> AppConfig:
    path = ROOT / "config.yaml"
    return load_config(path if path.is_file() else ROOT / "config.example.yaml")


@pytest.fixture(scope="module")
def e2e(tmp_path_factory) -> Iterator[E2ERun]:
    gold = load_gold_set(GOLD_PATH)
    if not gold:
        pytest.skip(f"fill in {GOLD_PATH.relative_to(ROOT)} first (10 hand-labelled sites)")
    email = _env("USER_AGENT_CONTACT_EMAIL")
    if not email:
        pytest.skip("set USER_AGENT_CONTACT_EMAIL (env or .env): it goes in the User-Agent")
    if len(gold) < 10:
        print(f"\nNote: the gold set has {len(gold)} sites; the spec asks for 10.")

    db_path = tmp_path_factory.mktemp("e2e") / "e2e.db"
    run = run_gold_set(
        gold, _config(), email, f"sqlite:///{db_path.as_posix()}", ollama_url=_env("OLLAMA_URL")
    )
    text = run.markdown()
    REPORT_PATH.write_text(text + "\n", encoding="utf-8")
    print("\n" + text)
    yield run


def test_label_accuracy(e2e: E2ERun) -> None:
    assert e2e.report.accuracy >= TARGET_ACCURACY, e2e.report.markdown()


def test_rerun_creates_no_duplicates(e2e: E2ERun) -> None:
    assert all(n == 0 for n in e2e.duplicates().values()), e2e.duplicates()
    first, second = e2e.counts
    assert first["websites"] == second["websites"] == len(e2e.gold) == e2e.gold_websites()
    assert second["link_policies"] <= len(e2e.gold)
    # old sample articles are pruned on re-crawl, not piled up
    assert second["sample_articles"] <= len(e2e.gold) * e2e.config.crawl.sample_articles
    domains = e2e.export_domains()
    assert len(domains) == len(set(domains))  # export: one row per site


def test_every_crawl_starts_with_robots_txt(e2e: E2ERun) -> None:
    assert any(r.is_request for r in e2e.log_rows())
    assert e2e.robots_order_violations() == []


def test_no_fetch_disallowed_by_robots_txt(e2e: E2ERun) -> None:
    assert e2e.disallowed_fetches() == []


def test_delays_respected(e2e: E2ERun) -> None:
    assert e2e.delay_violations() == []
