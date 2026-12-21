"""RQ job: process one domain.

Flow per attempt:
1. take the per-domain lock (another worker has it -> this duplicate exits quietly);
2. mark the run item ``running``;
3. call the site handler (the crawler, phase 4+);
4. success -> item ``done``; ``PermanentError`` -> straight to the DLQ;
   any other exception propagates so RQ retries it (``Retry`` with backoff).

``on_job_failure`` runs before RQ decides on a retry: it records the error, bumps
``retry_count`` and, on the last attempt, moves the domain to the dead-letter queue.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog
from redis import Redis
from rq import get_current_job
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig, load_config, load_settings
from prospector.queue.checkpoint import RunRepo
from prospector.queue.connection import get_redis
from prospector.queue.dlq import DeadLetterRepo
from prospector.queue.locks import DomainLock
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.models import ItemState
from prospector.storage.repositories import WebsiteRepo

log = structlog.get_logger(__name__)

HANDLER_ENV = "PROSPECTOR_SITE_HANDLER"
DEFAULT_HANDLER = "prospector.crawler.pipeline:crawl_site"

SiteHandler = Callable[[str, str, "WorkerContext"], Any]


class PermanentError(Exception):
    """Retrying cannot help (e.g. the domain no longer exists in the DB)."""


@dataclass
class WorkerContext:
    config: AppConfig
    session_factory: sessionmaker[Session]
    redis: Redis
    handler: SiteHandler
    contact_email: str | None = None
    ollama_url: str | None = None


_context: WorkerContext | None = None


def load_handler(path: str) -> SiteHandler:
    module, _, attr = path.partition(":")
    return getattr(importlib.import_module(module), attr)


def set_worker_context(ctx: WorkerContext | None) -> None:
    global _context
    _context = ctx


def get_worker_context() -> WorkerContext:
    """Built once per worker process from .env + config.yaml."""
    global _context
    if _context is None:
        settings = load_settings()
        _context = WorkerContext(
            config=load_config(),
            session_factory=make_session_factory(make_engine(settings.database_url)),
            redis=get_redis(settings.redis_url),
            handler=load_handler(os.environ.get(HANDLER_ENV, DEFAULT_HANDLER)),
            contact_email=settings.user_agent_contact_email,
            ollama_url=settings.ollama_url,
        )
    return _context


def _website_id(wc: WorkerContext, domain: str) -> int:
    with session_scope(wc.session_factory) as s:
        site = WebsiteRepo(s).get(domain)
        if site is None:
            raise PermanentError(f"domain {domain} is not in the websites table")
        return site.id


def process_domain(domain: str, run_id: str) -> str:
    wc = get_worker_context()
    job = get_current_job()
    bound = log.bind(domain=domain, run_id=run_id, job_id=job.id if job else None)

    lock = DomainLock(wc.redis, domain, wc.config.queue.lock_ttl)
    if not lock.acquire():
        bound.warning("job.locked", reason="another worker holds this domain")
        return "locked"
    try:
        try:
            website_id = _website_id(wc, domain)
        except PermanentError as exc:
            bound.error("job.dead", error=str(exc))
            return "dead"
        with session_scope(wc.session_factory) as s:
            RunRepo(s).set_item_state(run_id, website_id, ItemState.RUNNING, bump_attempt=True)

        try:
            result = wc.handler(domain, run_id, wc)
        except PermanentError as exc:
            retry_count = int(job.meta.get("retry_count", 0)) if job else 0
            with session_scope(wc.session_factory) as s:
                DeadLetterRepo(s).add(website_id, run_id, f"PermanentError: {exc}", retry_count)
                RunRepo(s).finish_if_done(run_id)
            bound.error("job.dead", error=str(exc))
            return "dead"

        with session_scope(wc.session_factory) as s:
            runs = RunRepo(s)
            runs.set_item_state(run_id, website_id, ItemState.DONE)
            runs.finish_if_done(run_id)
        bound.info("job.done", result=result)
        return str(result) if result is not None else "done"
    finally:
        lock.release()


def on_job_failure(job, connection, exc_type, exc_value, traceback) -> None:
    """RQ failure callback. Must never raise (it would replace the job's error)."""
    try:
        domain, run_id = job.args[0], job.args[1]
        wc = get_worker_context()
        error = f"{getattr(exc_type, '__name__', 'Error')}: {exc_value}"[:2000]
        retry_count = int(job.meta.get("retry_count", 0)) + 1
        job.meta["retry_count"] = retry_count
        job.meta["last_error"] = error
        job.save_meta()

        with session_scope(wc.session_factory) as s:
            site = WebsiteRepo(s).get(domain)
            if site is None:
                return
            if job.should_retry:
                RunRepo(s).set_item_state(run_id, site.id, ItemState.RETRYING, error=error)
                log.warning(
                    "job.retry", domain=domain, run_id=run_id, retry_count=retry_count, error=error
                )
            else:
                DeadLetterRepo(s).add(site.id, run_id, error, retry_count)
                RunRepo(s).finish_if_done(run_id)
                log.error("job.dead", domain=domain, run_id=run_id, error=error)
    except Exception:  # pragma: no cover - defensive
        log.exception("job.failure_callback_error", job_id=getattr(job, "id", None))
