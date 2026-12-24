"""RQ job: process one domain.

Flow per attempt:
1. take the per-domain lock, waiting for a dead worker's lock to expire; if another live
   worker keeps it, the job fails with ``DomainBusyError`` and RQ retries it later;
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
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog
from redis import Redis
from rq import get_current_job
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig, load_config, load_settings
from prospector.observability import alerts
from prospector.observability.logging import log_context
from prospector.queue.checkpoint import RunRepo
from prospector.queue.connection import get_redis
from prospector.queue.dlq import DeadLetterRepo
from prospector.queue.locks import DomainLock
from prospector.queue.run_state import RunStoppedError, begin_site, settle
from prospector.storage.app_settings import config_from_database
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.models import ItemState, RunStatus
from prospector.storage.repositories import CrawlLogRepo, WebsiteRepo

log = structlog.get_logger(__name__)

HANDLER_ENV = "PROSPECTOR_SITE_HANDLER"
DEFAULT_HANDLER = "prospector.crawler.pipeline:crawl_site"

SiteHandler = Callable[[str, str, "WorkerContext"], Any]


class DomainBusyError(Exception):
    """Another live worker is crawling this domain: try again later."""


class LockLostError(Exception):
    """Another worker may be crawling this site now. Tried again later."""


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
    alert_webhook_url: str | None = None
    # re-reads the configuration, so settings changed in the dashboard apply to the next site
    reload_config: Callable[[], AppConfig] | None = None
    lock: DomainLock | None = None  # of the site in work

    def refresh(self) -> None:
        if self.reload_config is not None:
            self.config = self.reload_config()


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
        base = load_config()

        def reload_config() -> AppConfig:
            return config_from_database(base, settings.database_url)

        _context = WorkerContext(
            config=reload_config(),
            reload_config=reload_config,
            session_factory=make_session_factory(make_engine(settings.database_url)),
            redis=get_redis(settings.redis_url),
            handler=load_handler(os.environ.get(HANDLER_ENV, DEFAULT_HANDLER)),
            contact_email=settings.user_agent_contact_email,
            ollama_url=settings.ollama_url,
            alert_webhook_url=(
                settings.alert_webhook_url.get_secret_value()
                if settings.alert_webhook_url
                else None
            ),
        )
    return _context


def _website_id(wc: WorkerContext, domain: str) -> int:
    with session_scope(wc.session_factory) as s:
        site = WebsiteRepo(s).get(domain)
        if site is None:
            raise PermanentError(f"domain {domain} is not in the websites table")
        return site.id


def _job_log(wc: WorkerContext, website_id: int | None, run_id: str, status: str,
             error: str | None = None, started: float | None = None) -> None:  # fmt: skip
    """A crawl_log row for the job stage (outcome + total time of the attempt)."""
    try:
        duration = int((time.monotonic() - started) * 1000) if started is not None else None
        with session_scope(wc.session_factory) as s:
            CrawlLogRepo(s).add(
                stage="job", status=status, website_id=website_id, run_id=run_id,
                error=error[:2000] if error else None, duration_ms=duration,
            )  # fmt: skip
    except Exception:  # pragma: no cover - logging must never break the job
        log.exception("job.crawl_log_failed")


def _after_item(wc: WorkerContext, run_id: str, *, dead: bool) -> None:
    """Close the run if this was its last site; send alerts. Never raises."""
    try:
        closed = settle(wc.session_factory, wc.redis, run_id) == RunStatus.COMPLETED
        url, cfg = wc.alert_webhook_url, wc.config.alerts
        with session_scope(wc.session_factory) as s:
            if dead:
                alerts.check_error_rate(s, run_id, url, cfg, wc.redis)
            if closed:
                log.info("run.finished", **alerts.run_stats(s, run_id)["states"])
                alerts.notify_run_finished(s, run_id, url, cfg)
    except Exception:  # pragma: no cover - defensive
        log.exception("run.after_item_failed")


def process_domain(domain: str, run_id: str) -> str:
    job = get_current_job()
    with log_context(run_id=run_id, domain=domain, job_id=job.id if job else None):
        return _process_domain(domain, run_id, job)


def _process_domain(domain: str, run_id: str, job) -> str:
    wc = get_worker_context()
    wc.refresh()
    started = time.monotonic()

    ttl = wc.config.queue.lock_ttl
    lock = DomainLock(wc.redis, domain, ttl)
    # a lock left behind by a killed worker expires within ttl; never drop the site silently
    if not lock.acquire(wait=ttl + 1):
        log.warning("job.locked", reason="another worker holds this domain")
        raise DomainBusyError(f"{domain} is being crawled by another worker")
    lock.keep_alive()
    wc.lock = lock
    try:
        try:
            website_id = _website_id(wc, domain)
        except PermanentError as exc:
            log.error("job.dead", error=str(exc))
            return "dead"
        if (turn := begin_site(wc.session_factory, run_id, website_id)) != "go":
            log.info("job.not_started", reason=turn)
            _after_item(wc, run_id, dead=False)
            return turn

        try:
            result = wc.handler(domain, run_id, wc)
        except RunStoppedError:
            with session_scope(wc.session_factory) as s:
                RunRepo(s).set_item_state(run_id, website_id, ItemState.STOPPED)
            _job_log(wc, website_id, run_id, "stopped", started=started)
            _after_item(wc, run_id, dead=False)
            return "stopped"
        except PermanentError as exc:
            retry_count = int(job.meta.get("retry_count", 0)) if job else 0
            with session_scope(wc.session_factory) as s:
                DeadLetterRepo(s).add(website_id, run_id, f"PermanentError: {exc}", retry_count)
            _job_log(wc, website_id, run_id, "error", f"PermanentError: {exc}", started)
            log.error("job.dead", error=str(exc))
            _after_item(wc, run_id, dead=True)
            return "dead"

        with session_scope(wc.session_factory) as s:
            site = WebsiteRepo(s).get_by_id(website_id)
            outcome = site.status if site is not None else None
            RunRepo(s).set_item_state(run_id, website_id, ItemState.DONE, outcome=outcome)
            DeadLetterRepo(s).remove([website_id])  # an earlier failure is settled now
        _job_log(wc, website_id, run_id, "ok", started=started)
        log.info("job.done", result=result, duration_ms=int((time.monotonic() - started) * 1000))
        _after_item(wc, run_id, dead=False)
        return str(result) if result is not None else "done"
    finally:
        wc.lock = None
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

        with log_context(run_id=run_id, domain=domain), session_scope(wc.session_factory) as s:
            site = WebsiteRepo(s).get(domain)
            if site is None:
                return
            website_id = site.id
            final = not job.should_retry
            if final:
                DeadLetterRepo(s).add(website_id, run_id, error, retry_count)
            else:
                RunRepo(s).set_item_state(run_id, website_id, ItemState.RETRYING, error=error)
        with log_context(run_id=run_id, domain=domain):
            _job_log(wc, website_id, run_id, "error" if final else "retrying", error)
            if final:
                log.error("job.dead", error=error, retry_count=retry_count)
                _after_item(wc, run_id, dead=True)
            else:
                log.warning("job.retry", retry_count=retry_count, error=error)
                _after_item(wc, run_id, dead=False)  # a pause may have waited for this site
    except Exception:  # pragma: no cover - defensive
        log.exception("job.failure_callback_error", job_id=getattr(job, "id", None))
