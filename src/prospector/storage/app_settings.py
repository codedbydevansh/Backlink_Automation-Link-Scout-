"""Settings changed in the dashboard, kept in the database on top of ``config.yaml``.

Only the differences are stored. The CLI, the workers and the dashboard all build their
configuration with :func:`effective_config`, so they always agree.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from prospector.config import AppConfig, ConfigError, _format_validation_error
from prospector.storage import audit
from prospector.storage.models import AppSetting, utcnow

CONFIG_KEY = "config"
PROFILE_KEY = "profile"
DEFAULT_NAME = "dashboard"
MIN_POLITE_DELAY = 2.0  # seconds; the dashboard cannot go below it

# section -> fields that may be changed here. Nothing else is accepted.
EDITABLE: dict[str, tuple[str, ...]] = {
    "": ("niches", "footprints", "blocklist"),
    "search": ("max_pages", "monthly_budget", "daily_budget"),
    "crawl": (
        "min_delay", "max_delay", "max_retries", "max_pages_per_site", "sample_articles",
        "recrawl_after_days",
    ),
    "schedule": ("enabled", "run_at"),
}  # fmt: skip


def merge(base: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in changes.items():
        both = isinstance(value, dict) and isinstance(out.get(key), dict)
        out[key] = merge(out[key], value) if both else value
    return out


def get_value(session: Session, key: str) -> dict[str, Any]:
    row = session.get(AppSetting, key, populate_existing=True)
    return dict(row.value) if row is not None else {}


def set_value(session: Session, key: str, value: dict[str, Any]) -> None:
    row = session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=value, updated_at=utcnow()))
    else:
        row.value, row.updated_at = value, utcnow()
    session.flush()


def effective_config(base: AppConfig, changes: dict[str, Any]) -> AppConfig:
    if not changes:
        return base
    try:
        return AppConfig.model_validate(merge(base.model_dump(mode="json"), changes))
    except ValidationError as exc:
        raise ConfigError(_format_validation_error("settings", exc)) from None


def config_from_database(base: AppConfig, database_url: str) -> AppConfig:
    """``base`` with the saved changes; just ``base`` while the database is not there yet."""
    try:
        kwargs = {} if database_url.startswith("sqlite") else {
            "connect_args": {"connect_timeout": 3}
        }  # fmt: skip
        engine = create_engine(database_url, **kwargs)
        try:
            with Session(engine) as session:
                if not inspect(engine).has_table(AppSetting.__tablename__):
                    return base
                return effective_config(base, get_value(session, CONFIG_KEY))
        finally:
            engine.dispose()
    except SQLAlchemyError:
        return base


def _picked(changes: dict[str, Any]) -> dict[str, Any]:
    """Only editable fields; anything else is an error, not silently dropped."""
    out: dict[str, Any] = {}
    for key, value in changes.items():
        if key in EDITABLE[""]:
            out[key] = value
        elif key in EDITABLE and isinstance(value, dict):
            unknown = set(value) - set(EDITABLE[key])
            if unknown:
                raise ConfigError(f"{key}.{sorted(unknown)[0]} cannot be changed here")
            out[key] = dict(value)
        else:
            raise ConfigError(f"{key} cannot be changed here")
    return out


def save_changes(
    session: Session, base: AppConfig, changes: dict[str, Any], *, actor: str
) -> AppConfig:
    """Validate and store ``changes`` (merged with earlier ones); returns the new config."""
    before = get_value(session, CONFIG_KEY)
    wanted = merge(before, _picked(changes))
    config = effective_config(base, wanted)
    if config.crawl.min_delay < min(MIN_POLITE_DELAY, base.crawl.min_delay):
        raise ConfigError(f"crawl.min_delay cannot be below {MIN_POLITE_DELAY:g} seconds")
    # keep only what differs from config.yaml, in its validated form
    new, original = config.model_dump(mode="json"), base.model_dump(mode="json")
    diff: dict[str, Any] = {k: new[k] for k in EDITABLE[""] if new[k] != original[k]}
    for section, names in EDITABLE.items():
        if section:
            part = {n: new[section][n] for n in names if new[section][n] != original[section][n]}
            if part:
                diff[section] = part
    if diff != before:
        set_value(session, CONFIG_KEY, diff)
        audit.record(session, actor, "settings.change", "settings", "config", old=before, new=diff)
    return config


def display_name(session: Session) -> str:
    return get_value(session, PROFILE_KEY).get("name") or DEFAULT_NAME
