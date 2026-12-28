"""Settings: secrets from ``.env`` / environment, behaviour from ``config.yaml``.

Both are validated on load. Invalid values raise :class:`ConfigError` with a message that
names every offending field, so the process fails fast instead of half-way through a run.
"""

from __future__ import annotations

import os
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from prospector.domain_utils import InvalidDomainError, normalise_domain

DEFAULT_CONFIG_PATH = Path("config.yaml")
CONFIG_PATH_ENV = "PROSPECTOR_CONFIG"
DATA_DIR_ENV = "PROSPECTOR_DATA_DIR"


class ConfigError(RuntimeError):
    """Configuration is missing or invalid."""


def _format_validation_error(source: str, exc: ValidationError) -> str:
    lines = [f"Invalid {source}:"]
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        msg = err["msg"].removeprefix("Value error, ")
        lines.append(f"  - {loc}: {msg}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- .env


# docker-compose.yml gives the dashboard this word where the workers get a login or a key. It
# says "there is one", and must never be sent to anybody as if it were the login.
KEPT_ELSEWHERE = "configured"


class Settings(BaseSettings):
    """Secrets and connection strings. Read from the environment and ``.env``."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    redis_url: str = "redis://localhost:6379/0"
    log_format: Literal["json", "console"] = "json"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    serpapi_key: SecretStr | None = None
    dataforseo_login: SecretStr | None = None
    dataforseo_password: SecretStr | None = None
    sentry_dsn: SecretStr | None = None
    alert_webhook_url: SecretStr | None = None
    ollama_url: str | None = None
    user_agent_contact_email: str | None = None
    google_service_account_file: str | None = None
    # the dashboard. Reachable from this computer only, unless a password is set.
    dashboard_password: SecretStr | None = None
    dashboard_allowed_hosts: str | None = None  # extra host names, comma separated
    # set by docker-compose.yml: the container port is published on 127.0.0.1 only
    dashboard_published_locally: bool = False

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_none(cls, value: Any, info: ValidationInfo) -> Any:
        if info.field_name == "dashboard_published_locally" and not str(value).strip():
            return False
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url")
    @classmethod
    def _check_db_url(cls, value: str) -> str:
        if not value.startswith(("postgresql", "sqlite")):
            raise ValueError("must be a postgresql:// or sqlite:// SQLAlchemy URL")
        return value

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://", "unix://")):
            raise ValueError("must start with redis://, rediss:// or unix://")
        return value

    @field_validator("user_agent_contact_email")
    @classmethod
    def _check_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        local, _, domain = value.partition("@")
        if not local or "." not in domain or " " in value:
            raise ValueError("must be a valid email address")
        return value.strip()


# ---------------------------------------------------------------------- config.yaml


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SearchConfig(_Strict):
    """One page is one paid search and holds about 10 results; Google allows no more."""

    provider: Literal["serpapi", "dataforseo"] = "serpapi"
    max_pages: int = Field(3, ge=1, le=10)
    monthly_budget: int = Field(250, ge=0, description="Max paid searches (pages) per month")
    daily_budget: int | None = Field(None, ge=0, description="The same per day (UTC); null = none")
    variants: list[Literal["phrase", "intitle", "inurl"]] | None = Field(
        None, min_length=1, description="Query forms; null = all, or phrase only for dataforseo"
    )
    location_code: int = Field(2840, description="dataforseo: country of the search (2840 = US)")
    language_code: str = Field("en", min_length=2, description="dataforseo: search language")

    @property
    def query_variants(self) -> tuple[str, ...]:
        """DataForSEO charges 5 times the price for intitle: and inurl:."""
        if self.variants:
            return tuple(dict.fromkeys(self.variants))
        return ("phrase",) if self.provider == "dataforseo" else ("phrase", "intitle", "inurl")


class CrawlConfig(_Strict):
    min_delay: float = Field(2, ge=0)
    max_delay: float = Field(5, ge=0)
    timeout: float = Field(20, gt=0)
    max_retries: int = Field(3, ge=0, le=10)
    max_pages_per_site: int = Field(25, ge=1, le=500)
    sample_articles: int = Field(5, ge=1, le=20)
    recrawl_after_days: int = Field(30, ge=0)
    js_fallback: bool = Field(True, description="Render JS-only pages with Playwright if installed")
    max_crawl_delay: float = Field(
        60, ge=0, description="Skip sites whose robots.txt Crawl-delay is longer than this"
    )

    @model_validator(mode="after")
    def _delays_ordered(self) -> CrawlConfig:
        if self.max_delay < self.min_delay:
            raise ValueError(
                f"crawl.max_delay ({self.max_delay}) must be >= crawl.min_delay ({self.min_delay})"
            )
        return self


class ClassifierConfig(_Strict):
    dofollow_threshold: float = Field(0.8, ge=0, le=1)
    nofollow_threshold: float = Field(0.2, ge=0, le=1)

    @model_validator(mode="after")
    def _thresholds_ordered(self) -> ClassifierConfig:
        if self.nofollow_threshold >= self.dofollow_threshold:
            raise ValueError(
                "classifier.nofollow_threshold must be lower than classifier.dofollow_threshold"
            )
        return self


class ExtractionConfig(_Strict):
    ollama_model: str = Field(
        "llama3.2", min_length=1, description="Used only if OLLAMA_URL is set"
    )
    ollama_timeout: float = Field(60, gt=0)
    summary_sentences: int = Field(3, ge=1, le=10)


class AlertsConfig(_Strict):
    """Webhook alerts (ALERT_WEBHOOK_URL in .env, Discord or Slack)."""

    on_run_finish: bool = True
    error_rate_threshold: float | None = Field(
        0.3, gt=0, le=1, description="Alert when dead/finished sites reach this share"
    )
    min_items: int = Field(10, ge=1, description="Finished sites before the rate is judged")


class ScheduleConfig(_Strict):
    """The docker-compose scheduler service (`prospector scheduler`)."""

    enabled: bool = Field(False, description="Off by default: a daily run costs searches")
    run_at: str = Field("02:00", description="Daily start time, HH:MM UTC")
    discover: bool = Field(True, description="Run discovery before the crawl")
    purge_contacts_months: int | None = Field(12, ge=1, description="null = keep forever")
    keep_pages_days: int | None = Field(
        30, ge=1, description="Copies of crawled pages (data/pages); null = keep forever"
    )

    @field_validator("run_at")
    @classmethod
    def _hhmm(cls, value: str) -> str:
        from prospector.scheduler import parse_hhmm

        parse_hhmm(value)
        return value


class QueueConfig(_Strict):
    """Worker queue tuning. Retry count is ``crawl.max_retries``."""

    retry_intervals: list[int] = Field(
        default_factory=lambda: [60, 300, 900],
        min_length=1,
        description="Seconds to wait before retry 1, 2, 3... (last value repeats).",
    )
    job_timeout: int = Field(1800, ge=30, description="Hard limit for one site, seconds")
    lock_ttl: int = Field(
        60, ge=3, le=3600,
        description="Seconds until the lock of a killed worker expires (live ones renew it)",
    )  # fmt: skip

    @field_validator("retry_intervals")
    @classmethod
    def _non_negative(cls, values: list[int]) -> list[int]:
        if any(v < 0 for v in values):
            raise ValueError("retry intervals must be >= 0 seconds")
        return values


class AppConfig(_Strict):
    niches: list[str] = Field(min_length=1)
    footprints: list[str] = Field(min_length=1)
    search: SearchConfig = SearchConfig()
    crawl: CrawlConfig = CrawlConfig()
    classifier: ClassifierConfig = ClassifierConfig()
    extraction: ExtractionConfig = ExtractionConfig()
    alerts: AlertsConfig = AlertsConfig()
    schedule: ScheduleConfig = ScheduleConfig()
    queue: QueueConfig = QueueConfig()
    blocklist: list[str] = Field(default_factory=list)
    seed_csv: Path | None = None
    google_sheet_id: str | None = None
    # where `prospector export --sheet` writes (default: google_sheet_id, in its own tab)
    leads_sheet_id: str | None = None
    leads_worksheet: str = Field("Leads", min_length=1)

    @field_validator("niches", "footprints")
    @classmethod
    def _clean_strings(cls, values: list[str]) -> list[str]:
        cleaned = [v.strip() for v in values if v and v.strip()]
        if not cleaned:
            raise ValueError("must contain at least one non-empty entry")
        # keep order, drop case-insensitive duplicates
        seen: set[str] = set()
        out: list[str] = []
        for v in cleaned:
            if v.lower() not in seen:
                seen.add(v.lower())
                out.append(v)
        return out

    @field_validator("blocklist")
    @classmethod
    def _normalise_blocklist(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for v in values:
            try:
                domain = normalise_domain(v)
            except InvalidDomainError as exc:
                raise ValueError(f"invalid blocklist entry {v!r}: {exc}") from exc
            if domain not in out:
                out.append(domain)
        return out


# ------------------------------------------------------------------------- loading


def load_settings(**overrides: Any) -> Settings:
    """Load secrets from env/.env. Keyword overrides win (used by tests)."""
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        raise ConfigError(
            _format_validation_error("environment (.env)", exc)
            + "\nThe README lists the expected variables (.env)."
        ) from None


def resolve_config_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    return Path(os.environ.get(CONFIG_PATH_ENV, DEFAULT_CONFIG_PATH))


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load and validate ``config.yaml`` (or ``$PROSPECTOR_CONFIG``)."""
    cfg_path = resolve_config_path(path)
    if not cfg_path.is_file():
        raise ConfigError(
            f"Config file not found: {cfg_path}. "
            "Copy config.example.yaml to config.yaml and edit it."
        )
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{cfg_path} is not valid YAML: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{cfg_path} must contain a YAML mapping at the top level")
    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(str(cfg_path), exc)) from None


def data_dir() -> Path:
    """Local, git-ignored working files: saved search responses and page copies."""
    return Path(os.environ.get(DATA_DIR_ENV) or "data").resolve()


class AppContext:
    """Settings + config, loaded lazily so commands only validate what they use."""

    def __init__(
        self,
        settings: Settings | None = None,
        config: AppConfig | None = None,
        config_path: str | Path | None = None,
    ) -> None:
        self._settings = settings
        self._config = config
        self._config_path = config_path

    @cached_property
    def settings(self) -> Settings:
        return self._settings or load_settings()

    @property
    def config_path(self) -> Path:
        return resolve_config_path(self._config_path).resolve()

    @cached_property
    def file_config(self) -> AppConfig:
        """config.yaml alone, without the changes made in the dashboard."""
        return self._config or load_config(self._config_path)

    @cached_property
    def config(self) -> AppConfig:
        """The configuration in effect: config.yaml plus the saved dashboard changes."""
        base = self.file_config
        if self._config is not None:
            return base
        try:
            url = self.settings.database_url
        except ConfigError:
            return base  # commands that need the database report this themselves
        from prospector.storage.app_settings import config_from_database

        return config_from_database(base, url)

    def require_search_key(self) -> SecretStr:
        """API key for the configured search provider, or a clear error."""
        provider = self.config.search.provider
        if provider == "serpapi":
            if self.settings.serpapi_key is None:
                raise ConfigError("SERPAPI_KEY is not set (search.provider is 'serpapi').")
            return self.settings.serpapi_key
        raise ConfigError(f"search provider {provider!r} does not use an API key")

    def require_dataforseo_login(self) -> tuple[SecretStr, SecretStr]:
        login, password = self.settings.dataforseo_login, self.settings.dataforseo_password
        missing = [
            name
            for name, value in (("DATAFORSEO_LOGIN", login), ("DATAFORSEO_PASSWORD", password))
            if value is None
        ]
        if missing:
            raise ConfigError(f"{' and '.join(missing)} not set (search.provider is 'dataforseo').")
        return login, password

    def require_contact_email(self) -> str:
        """Contact email for the crawler User-Agent; crawling without it is refused."""
        if not self.settings.user_agent_contact_email:
            raise ConfigError(
                "USER_AGENT_CONTACT_EMAIL is not set. The crawler identifies itself with a "
                "contact address and will not run without one."
            )
        return self.settings.user_agent_contact_email
