"""`prospector discover` end to end: CLI -> SerpAPI (respx) -> SQLite file DB."""

import json
from pathlib import Path

import httpx
import pytest
import respx
import yaml
from typer.testing import CliRunner

from prospector.cli import app
from prospector.discovery.providers.serpapi import ACCOUNT_URL, SERPAPI_URL
from prospector.storage import migrate
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.repositories import Repos

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "serpapi"


@pytest.fixture
def setup(tmp_path: Path, monkeypatch):
    db_url = f"sqlite:///{(tmp_path / 'p.db').as_posix()}"
    migrate.upgrade(db_url)
    (tmp_path / "seeds.csv").write_text("domain,niche\nseed-site.com,seo\n", encoding="utf-8")
    cfg = {
        "niches": ["digital marketing"],
        "footprints": ["write for us"],
        "search": {"provider": "serpapi", "max_pages": 2, "monthly_budget": 50},
        "seed_csv": "seeds.csv",
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("SERPAPI_KEY", "cli-test-key")
    return db_url


def _invoke(*args: str):
    return CliRunner().invoke(app, list(args), env={"COLUMNS": "200"})


def test_dry_run_sends_nothing(setup) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(SERPAPI_URL)
        result = _invoke("discover", "--dry-run", "--niche", "ai services")
    assert result.exit_code == 0, result.output
    assert 'intitle:"write for us" ai services' in result.output
    assert "at most 6 searches" in result.output
    assert route.call_count == 0


@respx.mock
def test_discover_stores_sites(setup) -> None:
    page1 = json.loads((FIX / "page1.json").read_text(encoding="utf-8"))
    page2 = json.loads((FIX / "page2_last.json").read_text(encoding="utf-8"))

    def respond(request: httpx.Request) -> httpx.Response:
        start = request.url.params["start"]
        return httpx.Response(200, json=page1 if start == "0" else page2)

    route = respx.get(SERPAPI_URL).mock(side_effect=respond)
    respx.get(ACCOUNT_URL).respond(json={"api_key": "cli-test-key", "total_searches_left": 80})
    result = _invoke("discover")
    assert result.exit_code == 0, result.output
    # the cost is printed before the first search
    assert "planned searches:    up to 6 (3 queries x 2 pages" in result.output
    assert "account has left: 80" in result.output
    assert route.call_count == 6  # 3 variants x 2 pages
    assert "cli-test-key" not in result.output

    factory = make_session_factory(make_engine(setup))
    with session_scope(factory) as s:
        repo = Repos(s).websites
        domains = {w.domain for w in repo.list_by_status("new")}
    assert {
        "growthblog.com",
        "marketerhub.io",
        "seoweekly.co.in",
        "agency-one.com",
        "xn--bcher-marketing-zvb.de",
        "techwriters.dev",
        "startupnotes.in",
        "seed-site.com",
    } <= domains
    assert "medium.com" not in domains and "facebook.com" not in domains

    # Re-run: zero paid requests, zero duplicates.
    result = _invoke("discover")
    assert result.exit_code == 0, result.output
    assert route.call_count == 6
    assert "requests sent:       0" in result.output
    with session_scope(factory) as s:
        assert len(Repos(s).websites.list_by_status("new")) == len(domains)


def test_missing_key_is_clear(setup, monkeypatch) -> None:
    monkeypatch.delenv("SERPAPI_KEY")
    result = _invoke("discover")
    assert result.exit_code == 2
    assert "SERPAPI_KEY is not set" in result.output


@respx.mock
def test_bad_key_is_clear(setup) -> None:
    for url in (SERPAPI_URL, ACCOUNT_URL):
        respx.get(url).respond(401, json={"error": "Invalid API key."})
    result = _invoke("discover")
    assert result.exit_code == 2
    assert "rejected the API key" in result.output


def test_missing_tables_are_clear(tmp_path, monkeypatch, setup) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'empty.db').as_posix()}")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(ACCOUNT_URL).respond(json={"total_searches_left": 80})
        result = _invoke("discover")
    assert result.exit_code == 2
    assert "prospector init-db" in result.output
