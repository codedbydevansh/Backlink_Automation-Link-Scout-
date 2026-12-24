"""Daily scheduler (the docker-compose ``scheduler`` service).

At every start and once a day at ``schedule.run_at`` (UTC) it cleans up (data retention):
1. contacts not seen for ``schedule.purge_contacts_months``;
2. copies of crawled pages older than ``schedule.keep_pages_days``. They hold personal data too.

Once a day it also starts a run, but only if ``schedule.enabled`` is set in config.yaml or in
the dashboard, because a run costs searches: search every niche (if ``schedule.discover`` and
the search login is set; the monthly budget still applies) and crawl what is found. If a run is
still open, it leaves that one alone. The ``worker`` containers do the work.

A failed step is logged and alerted, and the next steps still run. ``--once`` runs the
job immediately and exits, so a host crontab or an Airflow task can drive it instead.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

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


def purge_pages(folder: Path, days: int, now: float | None = None) -> int:
    """Delete the page copies (one folder per run) that nobody added to for ``days`` days."""
    if not folder.is_dir():
        return 0
    limit = (time.time() if now is None else now) - days * 86400
    gone = 0
    for run in folder.iterdir():
        if run.is_symlink() or not run.is_dir():
            continue
        newest = max(p.lstat().st_mtime for p in (run, *run.iterdir()))
        if newest < limit:
            shutil.rmtree(run)
            gone += 1
    return gone


def cleanup_steps(app_ctx) -> list[Step]:
    """Data retention. Runs whether or not the daily run is switched on."""
    from prospector.config import data_dir
    from prospector.storage.db import make_engine, make_session_factory, session_scope
    from prospector.storage.repositories import Repos, months_ago

    schedule = app_ctx.config.schedule
    steps: list[Step] = []
    if months := schedule.purge_contacts_months:

        def contacts() -> str:
            engine = make_engine(app_ctx.settings.database_url)
            with session_scope(make_session_factory(engine)) as s:
                n = Repos(s).contacts.purge_older_than(months_ago(months))
            engine.dispose()
            return f"deleted {n} contact(s) older than {months} months"

        steps.append(("purge-contacts", contacts))
    if days := schedule.keep_pages_days:

        def pages() -> str:
            n = purge_pages(data_dir() / "pages", days)
            return f"deleted the page copies of {n} run(s) older than {days} days"

        steps.append(("purge-pages", pages))
    return steps


def daily_steps(app_ctx) -> list[Step]:
    """The production steps, bound to settings/config from ``app_ctx``."""
    from prospector.config import ConfigError
    from prospector.discovery.providers import make_provider
    from prospector.queue import connection
    from prospector.queue.control import ActiveRunError, request_run
    from prospector.storage.db import make_engine, make_session_factory

    cfg = app_ctx.config
    factory = make_session_factory(make_engine(app_ctx.settings.database_url))
    steps = cleanup_steps(app_ctx)

    def run() -> str:
        pages, note = 0, "search is switched off"
        if cfg.schedule.discover:
            try:
                make_provider(app_ctx)
                pages, note = cfg.search.max_pages, f"up to {cfg.search.max_pages} pages per query"
            except ConfigError as exc:
                note = f"no search ({exc})"
        conn = connection.get_redis(app_ctx.settings.redis_url)
        try:
            run_id = request_run(
                factory, conn, cfg, pages=pages, source="scheduler", actor="scheduler"
            )
        except ActiveRunError as exc:
            return f"run {exc.run_id} is still open; nothing started"
        finally:
            conn.close()
        return f"started run {run_id}: {note}"

    steps.append(("run", run))
    return steps


def notify(report: DailyReport, webhook_url: str | None) -> None:
    """Alert only when a step failed; the run-finished alert reports normal results."""
    if report.ok or not webhook_url:
        return
    from prospector.observability.alerts import send_alert

    send_alert(webhook_url, report.message())


def run_forever(
    job: Callable[[], object],
    run_at: str | Callable[[], str | None],
    *,
    now: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    max_cycles: int | None = None,
) -> None:
    """Sleep until each ``run_at`` (UTC) and run ``job``. ``run_at`` may be a function: it is
    asked again at every wake-up, so changed settings apply without a restart, and ``None``
    means switched off. ``max_cycles`` is for tests."""
    current = run_at if callable(run_at) else lambda: run_at
    cycles = 0
    planned: str | None = None
    due = now()
    while max_cycles is None or cycles < max_cycles:
        wanted = current()
        if wanted != planned:
            planned = wanted
            if planned:
                due = next_run_time(now(), planned)
            log.info("schedule.planned", next_run=due.isoformat() if planned else "off")
        if planned is None:
            sleep(60)
            continue
        if (remaining := (due - now()).total_seconds()) > 0:
            sleep(min(remaining, 60 if callable(run_at) else 300))
            continue
        job()
        cycles += 1
        due = next_run_time(now(), planned)
