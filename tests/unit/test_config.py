from pathlib import Path

import pytest
import yaml

from prospector.config import (
    AppConfig,
    AppContext,
    ConfigError,
    load_config,
    load_settings,
)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"


def _write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


# ------------------------------------------------------------------- config.yaml


def test_example_config_loads() -> None:
    cfg = load_config(EXAMPLE)
    assert "digital marketing" in cfg.niches
    assert cfg.search.provider == "dataforseo"
    assert cfg.crawl.min_delay == 2 and cfg.crawl.max_delay == 5
    assert cfg.crawl.recrawl_after_days == 30
    assert cfg.classifier.dofollow_threshold == 0.8
    assert "medium.com" in cfg.blocklist
    assert cfg.extraction.ollama_model == "llama3.2" and cfg.extraction.summary_sentences == 3
    assert cfg.leads_sheet_id is None and cfg.leads_worksheet == "Leads"
    assert cfg.alerts.on_run_finish and cfg.alerts.error_rate_threshold == 0.3


def test_config_path_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path, {"niches": ["seo"], "footprints": ["write for us"]})
    monkeypatch.setenv("PROSPECTOR_CONFIG", str(path))
    cfg = load_config()
    assert cfg.niches == ["seo"]
    assert cfg.crawl.max_retries == 3  # defaults fill the rest


def test_missing_config_file_is_clear() -> None:
    with pytest.raises(ConfigError, match="Copy config.example.yaml"):
        load_config("does-not-exist.yaml")


def test_invalid_yaml(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("niches: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(path)


def test_non_mapping_yaml(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="mapping"):
        load_config(path)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["crawl"].update(min_delay=6), "max_delay"),
        (lambda d: d["classifier"].update(nofollow_threshold=0.9), "nofollow_threshold"),
        (lambda d: d["classifier"].update(dofollow_threshold=1.5), "classifier.dofollow_threshold"),
        (lambda d: d["search"].update(provider="google_cse"), "search.provider"),
        (lambda d: d["search"].update(monthly_budget=-1), "search.monthly_budget"),
        (lambda d: d.update(niches=[]), "niches"),
        (lambda d: d.update(niches=["  "]), "non-empty"),
        (lambda d: d["crawl"].update(timout=10), "crawl.timout"),  # typo is caught
        (lambda d: d.update(blocklist=["not a domain"]), "invalid blocklist entry"),
        (lambda d: d["extraction"].update(summary_sentences=0), "extraction.summary_sentences"),
        (lambda d: d["extraction"].update(ollama_model=""), "extraction.ollama_model"),
        (lambda d: d["alerts"].update(error_rate_threshold=1.5), "alerts.error_rate_threshold"),
        (lambda d: d["alerts"].update(min_items=0), "alerts.min_items"),
    ],
)
def test_invalid_config_values(tmp_path: Path, mutate, message: str) -> None:
    data = _example()
    mutate(data)
    with pytest.raises(ConfigError) as info:
        load_config(_write(tmp_path, data))
    assert message in str(info.value)


def test_config_errors_are_collected(tmp_path: Path) -> None:
    data = _example()
    data["search"]["max_pages"] = 0
    data["crawl"]["timeout"] = 0
    with pytest.raises(ConfigError) as info:
        load_config(_write(tmp_path, data))
    text = str(info.value)
    assert "search.max_pages" in text and "crawl.timeout" in text


def test_lists_are_cleaned_and_deduplicated() -> None:
    cfg = AppConfig(
        niches=[" SEO ", "seo", "web dev"],
        footprints=["write for us"],
        blocklist=["https://www.Facebook.com/", "facebook.com", "m.facebook.com"],
    )
    assert cfg.niches == ["SEO", "web dev"]
    assert cfg.blocklist == ["facebook.com"]


# --------------------------------------------------------------------------- .env


def test_settings_require_database_url() -> None:
    with pytest.raises(ConfigError, match="database_url"):
        load_settings()


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite:///x.db")
    monkeypatch.setenv("SERPAPI_KEY", "secret-key")
    monkeypatch.setenv("SENTRY_DSN", "")  # blank means unset
    s = load_settings()
    assert s.database_url == "sqlite:///x.db"
    assert s.serpapi_key.get_secret_value() == "secret-key"
    assert "secret-key" not in repr(s)
    assert s.sentry_dsn is None
    assert s.redis_url == "redis://localhost:6379/0"


def test_log_settings_from_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "DATABASE_URL=sqlite:///x.db\nLOG_FORMAT=console\nLOG_LEVEL=DEBUG\n", encoding="utf-8"
    )
    s = load_settings(_env_file=tmp_path / ".env")
    assert (s.log_format, s.log_level) == ("console", "DEBUG")
    with pytest.raises(ConfigError, match="log_format"):
        load_settings(log_format="xml")


def test_settings_from_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "DATABASE_URL=sqlite:///dot.db\nUSER_AGENT_CONTACT_EMAIL=ops@example.com\n",
        encoding="utf-8",
    )
    s = load_settings()  # cwd is tmp_path (conftest)
    assert s.database_url == "sqlite:///dot.db"
    assert s.user_agent_contact_email == "ops@example.com"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"database_url": "mysql://x"}, "database_url"),
        ({"database_url": "sqlite://", "redis_url": "http://x"}, "redis_url"),
        ({"database_url": "sqlite://", "user_agent_contact_email": "nope"}, "user_agent"),
    ],
)
def test_settings_validation(overrides: dict, field: str) -> None:
    with pytest.raises(ConfigError, match=field):
        load_settings(**overrides)


def test_context_requires_keys_lazily() -> None:
    cfg = load_config(EXAMPLE)  # the example uses DataForSEO; this is the SerpApi path
    cfg = cfg.model_copy(update={"search": cfg.search.model_copy(update={"provider": "serpapi"})})
    ctx = AppContext(settings=load_settings(database_url="sqlite://"), config=cfg)
    with pytest.raises(ConfigError, match="SERPAPI_KEY"):
        ctx.require_search_key()
    with pytest.raises(ConfigError, match="USER_AGENT_CONTACT_EMAIL"):
        ctx.require_contact_email()

    ctx = AppContext(
        settings=load_settings(
            database_url="sqlite://", serpapi_key="k", user_agent_contact_email="a@b.co"
        ),
        config=cfg,
    )
    assert ctx.require_search_key().get_secret_value() == "k"
    assert ctx.require_contact_email() == "a@b.co"
