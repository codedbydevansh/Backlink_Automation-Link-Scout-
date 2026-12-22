"""Shared fixtures: database, Redis and a clean environment.

By default tests use in-memory SQLite and fakeredis, so they run anywhere. With
``TEST_DATABASE_URL`` / ``TEST_REDIS_URL`` set, the same tests run on real PostgreSQL and
Redis (CI does both). Each test gets its own schema / an empty Redis database, so point
them at throwaway servers: that Redis database is flushed.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import fakeredis
import pytest
from redis import Redis
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from prospector.storage.db import make_engine, make_session_factory
from prospector.storage.models import Base
from prospector.storage.repositories import Repos

ENV_VARS = (
    "DATABASE_URL",
    "REDIS_URL",
    "SERPAPI_KEY",
    "DATAFORSEO_LOGIN",
    "DATAFORSEO_PASSWORD",
    "SENTRY_DSN",
    "ALERT_WEBHOOK_URL",
    "OLLAMA_URL",
    "USER_AGENT_CONTACT_EMAIL",
    "PROSPECTOR_CONFIG",
    "PROSPECTOR_DATA_DIR",
    "PROSPECTOR_ENV",
    "PROSPECTOR_TEST_HOSTS",
)
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL")


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Tests never read the developer's real environment or .env file."""
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def database_url() -> Iterator[str]:
    """An empty database: in-memory SQLite, or a fresh schema on a real PostgreSQL."""
    if not TEST_DATABASE_URL:
        yield "sqlite://"
        return
    schema = f"t_{uuid.uuid4().hex}"
    admin = make_engine(TEST_DATABASE_URL)
    with admin.begin() as c:
        c.execute(text(f"CREATE SCHEMA {schema}"))
    yield f"{TEST_DATABASE_URL}?options=-csearch_path%3D{schema}"
    with admin.begin() as c:
        c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    admin.dispose()


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    eng = make_engine(database_url)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def conn() -> Iterator[Redis]:
    if not TEST_REDIS_URL:
        yield fakeredis.FakeStrictRedis(server=fakeredis.FakeServer())
        return
    real = Redis.from_url(TEST_REDIS_URL)
    real.flushdb()
    yield real
    real.flushdb()
    real.close()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    factory = make_session_factory(engine)
    with factory() as s:
        yield s


@pytest.fixture
def repos(session: Session) -> Repos:
    return Repos(session)
