"""Daily scheduler (the docker-compose ``scheduler`` service).

Once a day at ``schedule.run_at`` (UTC):
1. purge contacts not seen for ``schedule.purge_contacts_months`` (data retention);
2. discovery for every niche, if ``schedule.discover`` and its login or key is set
   (the monthly search budget still applies);
3. start a crawl run for the new sites, or resume the previous run if it is unfinished.
   Only jobs are enqueued: the ``worker`` containers do the crawling.

A failed step is logged and alerted, and the next steps still run. ``--once`` runs the
job immediately and exits, so a host crontab or an Airflow task can drive it instead.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import structlog

from prospector.storage.models import utcnow

log = structlog.get_logger(__name__)


def parse_hhmm(value: str) -> tuple[int, int]:
    try:
        hh, mm = value.split(":")
        hour, minute = int(hh), int(mm)
    except ValueError:
        raise ValueError(f"expected HH:MM, got {value!r}") from None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(f"expected HH:MM, got {value!r}")
    return hour, minute


def next_run_time(now: datetime, run_at: str) -> datetime:
    """The next ``run_at`` (UTC) strictly after ``now``."""
    hour, minute = parse_hhmm(run_at)
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(days=1)


@dataclass
class StepResult:
    name: str
    ok: bool
    detail: str


@dataclass
class DailyReport:
    started_at: datetime
    steps: list[StepResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.steps)

    def message(self) -> str:
        lines = [f"Prospector daily job ({self.started_at:%Y-%m-%d %H:%M} UTC):"]
        lines += [f"- {s.name}: {'ok' if s.ok else 'FAILED'} - {s.detail}" for s in self.steps]
        return "\n".join(lines)


Step = tuple[str, Callable[[], str]]


def run_steps(steps: list[Step], now: Callable[[], datetime] = utcnow) -> DailyReport:
    report = DailyReport(now())
    for name, fn in steps:
        try:
            detail = fn()
            report.steps.append(StepResult(name, True, detail))
            log.info("schedule.step_done", step=name, detail=detail)
        except Exception as exc:  # keep going: a discovery failure must not block crawling
            report.steps.append(StepResult(name, False, f"{type(exc).__name__}: {exc}"[:500]))
            log.exception("schedule.step_failed", step=name)
    return report


# ------------------------------------------------------------------ real steps


def daily_steps(app_ctx) -> list[Step]:
    """The production steps, bound to settings/config from ``app_ctx``."""
    import asyncio
    import uuid

    from prospector.config import ConfigError
    from prospector.queue.connection import get_redis
    from prospector.queue.runner import (
        NothingToResumeError,
        UnfinishedRunError,
        resume_run,
        start_run,
    )
    from prospector.storage.db import make_engine, make_session_factory, session_scope
    from prospector.storage.repositories import Repos, months_ago

    cfg = app_ctx.config
    factory = make_session_factory(make_engine(app_ctx.settings.database_url))
    steps: list[Step] = []

    if cfg.schedule.purge_contacts_months:
        months = cfg.schedule.purge_contacts_months

        def purge() -> str:
            with session_scope(factory) as s:
                n = Repos(s).contacts.purge_older_than(months_ago(months))
            return f"deleted {n} contact(s) older than {months} months"

        steps.append(("purge-contacts", purge))

    if cfg.schedule.discover:

        def discover() -> str:
            from prospector.discovery.providers import make_provider
            from prospector.discovery.service import DiscoveryService

            try:
                provider = make_provider(app_ctx)
            except ConfigError as exc:
                return f"skipped ({exc})"

            async def _run():
                async with provider:
                    service = DiscoveryService(cfg, factory, provider, run_id=uuid.uuid4().hex)
                    return await service.run(niche=None, seeds=_seeds(cfg))

            return " ".join(asyncio.run(_run()).summary_lines()[:3])

        steps.append(("discover", discover))

    def crawl() -> str:
        conn = get_redis(app_ctx.settings.redis_url)
        try:
            try:
                plan = start_run(factory, conn, cfg)
                return f"started run {plan.run_id}: {plan.enqueued} site(s) queued"
            except UnfinishedRunError:
                try:
                    plan = resume_run(factory, conn, cfg)
                except NothingToResumeError:
                    return "previous run still being processed; nothing to re-queue"
                return f"resumed run {plan.run_id}: {plan.enqueued} site(s) re-queued"
        finally:
            conn.close()

    steps.append(("crawl", crawl))
    return steps


def _seeds(cfg) -> list:
    """Seed CSV, if configured and present (the Sheet needs credentials: CLI only)."""
    from prospector.discovery.seeds import read_seed_csv

    if cfg.seed_csv and cfg.seed_csv.is_file():
        return read_seed_csv(cfg.seed_csv)
    return []


def notify(report: DailyReport, webhook_url: str | None) -> None:
    """Alert only when a step failed; the run-finished alert reports normal results."""
    if report.ok or not webhook_url:
        return
    from prospector.observability.alerts import send_alert

    send_alert(webhook_url, report.message())


def run_forever(
    job: Callable[[], object],
    run_at: str,
    *,
    now: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    max_cycles: int | None = None,
) -> None:
    """Sleep until each ``run_at`` (UTC) and run ``job``. ``max_cycles`` is for tests."""
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        due = next_run_time(now(), run_at)
        log.info("schedule.waiting", next_run=due.isoformat())
        while (remaining := (due - now()).total_seconds()) > 0:
            sleep(min(remaining, 300))  # wake up regularly: survives clock changes
        job()
        cycles += 1
