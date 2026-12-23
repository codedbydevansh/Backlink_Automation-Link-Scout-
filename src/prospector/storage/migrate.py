"""Run Alembic migrations from Python (used by ``prospector init-db`` and tests)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from prospector.storage.db import make_engine

MIGRATIONS_DIR_ENV = "PROSPECTOR_MIGRATIONS_DIR"
UPGRADE_LOCK = 7_318_204  # any number, the same everywhere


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


@contextmanager
def _one_at_a_time(database_url: str) -> Iterator[None]:
    """``init-db`` and the dashboard may start in the same second: the second one waits, and
    then finds nothing left to do."""
    engine = make_engine(database_url)
    try:
        if engine.dialect.name != "postgresql":
            yield
            return
        with engine.connect() as conn:  # closing the connection gives the lock back
            conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": UPGRADE_LOCK})
            yield
    finally:
        engine.dispose()


def upgrade(database_url: str, revision: str = "head") -> None:
    with _one_at_a_time(database_url):
        command.upgrade(alembic_config(database_url), revision)


def downgrade(database_url: str, revision: str) -> None:
    command.downgrade(alembic_config(database_url), revision)
