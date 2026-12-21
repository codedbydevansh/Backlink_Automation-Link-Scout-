"""Shared fixtures: in-memory SQLite database and clean environment."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from prospector.storage.db import make_engine, make_session_factory
from prospector.storage.models import Base
from prospector.storage.repositories import Repos

ENV_VARS = (
    "DATABASE_URL",
    "REDIS_URL",
    "SERPAPI_KEY",
    "SENTRY_DSN",
    "ALERT_WEBHOOK_URL",
    "OLLAMA_URL",
    "USER_AGENT_CONTACT_EMAIL",
    "PROSPECTOR_CONFIG",
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Tests never read the developer's real environment or .env file."""
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def engine() -> Iterator[Engine]:
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    factory = make_session_factory(engine)
    with factory() as s:
        yield s


@pytest.fixture
def repos(session: Session) -> Repos:
    return Repos(session)
