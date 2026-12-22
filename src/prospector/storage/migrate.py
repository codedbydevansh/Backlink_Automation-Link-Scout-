"""Run Alembic migrations from Python (used by ``prospector init-db`` and tests)."""

from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

MIGRATIONS_DIR_ENV = "PROSPECTOR_MIGRATIONS_DIR"


def migrations_dir() -> Path:
    override = os.environ.get(MIGRATIONS_DIR_ENV)
    if override:
        return Path(override)
    # src/prospector/storage/migrate.py -> project root
    return Path(__file__).resolve().parents[3] / "migrations"


def alembic_config(database_url: str) -> Config:
    path = migrations_dir()
    if not (path / "env.py").is_file():
        raise RuntimeError(
            f"Alembic migrations not found at {path}. Set {MIGRATIONS_DIR_ENV} to the "
            "project's migrations/ folder."
        )
    cfg = Config()
    cfg.set_main_option("script_location", str(path))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def head_revision() -> str | None:
    return ScriptDirectory(str(migrations_dir())).get_current_head()


def upgrade(database_url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(database_url), revision)


def downgrade(database_url: str, revision: str) -> None:
    command.downgrade(alembic_config(database_url), revision)
