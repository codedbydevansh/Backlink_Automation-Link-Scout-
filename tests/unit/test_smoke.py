"""Phase 0 smoke tests: package imports, CLI runs, example config is valid YAML."""

import importlib
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from prospector import __version__
from prospector.cli import app

ROOT = Path(__file__).resolve().parents[2]

SUBPACKAGES = [
    "discovery",
    "queue",
    "crawler",
    "extractors",
    "classifier",
    "storage",
    "outputs",
    "observability",
]


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackages_import(name: str) -> None:
    importlib.import_module(f"prospector.{name}")


def test_cli_help() -> None:
    result = CliRunner().invoke(app, ["--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    flat = " ".join(result.output.split())
    assert "no outreach" in flat
    assert "version" in flat


def test_cli_version() -> None:
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_example_config_has_required_sections() -> None:
    cfg = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    for key in ("niches", "footprints", "search", "crawl", "classifier", "blocklist"):
        assert key in cfg
    assert cfg["crawl"]["min_delay"] == 2
    assert cfg["crawl"]["max_delay"] == 5
    assert cfg["crawl"]["sample_articles"] == 5
    assert cfg["classifier"] == {"dofollow_threshold": 0.8, "nofollow_threshold": 0.2}


def test_readme_lists_every_env_variable() -> None:
    """There is no .env.example any more: the README is where a new user finds them."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for var in (
        "DATABASE_URL",
        "REDIS_URL",
        "SERPAPI_KEY",
        "DATAFORSEO_LOGIN",
        "DATAFORSEO_PASSWORD",
        "SENTRY_DSN",
        "ALERT_WEBHOOK_URL",
        "OLLAMA_URL",
        "USER_AGENT_CONTACT_EMAIL",
    ):
        assert f"`{var}`" in text, var
