"""structlog setup: one JSON object per line on stderr, with run_id and domain on every line.

``run_id`` / ``domain`` come from context variables bound with :func:`log_context`
(the queue binds them for each site job). Outside a job they are ``null``, so every
line has the same keys and log tools can filter on them.

Env: ``LOG_FORMAT`` = json (default) | console; ``LOG_LEVEL`` = INFO (default), DEBUG...
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, TextIO

import structlog

CONTEXT_KEYS = ("run_id", "domain")
_configured: dict[str, Any] = {}


def _ensure_context_keys(_logger, _method, event: dict) -> dict:
    for key in CONTEXT_KEYS:
        event.setdefault(key, None)
    return event


def _drop_secrets(_logger, _method, event: dict) -> dict:
    """Belt and braces: never log values of keys that look secret."""
    for key in list(event):
        if any(word in key.lower() for word in ("password", "secret", "api_key", "token", "dsn")):
            event[key] = "***"
    return event


def configure_logging(
    fmt: str | None = None, level: str | None = None, stream: TextIO | None = None
) -> None:
    """Idempotent; call at process start (CLI, worker processes)."""
    fmt = (fmt or os.environ.get("LOG_FORMAT") or "json").lower()
    level_name = (level or os.environ.get("LOG_LEVEL") or "INFO").upper()
    level_no = logging.getLevelName(level_name)
    if not isinstance(level_no, int):
        level_no = logging.INFO
    stream = stream or sys.stderr
    key = (fmt, level_no, id(stream))
    if _configured.get("key") == key:
        return

    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _ensure_context_keys,
        _drop_secrets,
    ]
    renderer = (
        structlog.dev.ConsoleRenderer(colors=False)
        if fmt == "console"
        else structlog.processors.JSONRenderer(sort_keys=False)
    )
    structlog.configure(
        processors=[
            *shared,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    # stdlib loggers (rq, alembic, httpx...) go through the same JSON renderer
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            renderer,
        ],
    )
    handler = logging.StreamHandler(stream)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    for old in list(root.handlers):
        if getattr(old, "_prospector", False):
            root.removeHandler(old)
    handler._prospector = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level_no)
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(max(level_no, logging.WARNING))
    _configured["key"] = key


@contextmanager
def log_context(**values: Any) -> Iterator[None]:
    """Bind e.g. run_id/domain for every log line inside the block (this thread/task)."""
    with structlog.contextvars.bound_contextvars(**values):
        yield
