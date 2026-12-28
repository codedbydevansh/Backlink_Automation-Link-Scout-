"""The part of run control that workers use: may I take this site, must I stop, are we done?

See ``control.py`` for the states and for starting, pausing and stopping.
"""

from __future__ import annotations

from collections.abc import Callable

import structlog
from redis import Redis
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from prospector.queue.checkpoint import RunRepo
from prospector.queue.locks import is_locked
from prospector.queue.numbers_job import run_ended
from prospector.storage.db import session_scope
from prospector.storage.models import (
    UNFINISHED_STATES,
    CrawlRun,
    ItemState,
    RunItem,
    RunPhase,
    RunStatus,
    utcnow,
)

log = structlog.get_logger(__name__)

HELD = (RunStatus.PAUSING.value, RunStatus.PAUSED.value)
ENDED = (RunStatus.STOPPING.value, RunStatus.STOPPED.value)


class RunStoppedError(Exception):
    """Raised between two pages when the run is being stopped."""


def discovery_lock_name(run_id: str) -> str:
    return f"discovery-{run_id}"


# --------------------------------------------------------------------- asked by workers


def begin_site(factory: sessionmaker[Session], run_id: str, website_id: int) -> str:
    """Claim a site: "go", "held" (paused: it stays pending) or "stopped"."""
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.lock(run_id)
        if run is not None and run.status in HELD:
            runs.set_item_state(run_id, website_id, ItemState.PENDING)
            return "held"
        if run is not None and run.status in ENDED:
            runs.set_item_state(run_id, website_id, ItemState.STOPPED)
            return "stopped"
        if run is not None and run.status == RunStatus.QUEUED.value:
            runs.set_status(run, RunStatus.RUNNING)
        runs.set_item_state(run_id, website_id, ItemState.RUNNING, bump_attempt=True)
        return "go"


def stop_check(factory: sessionmaker[Session], run_id: str) -> Callable[[], None]:
    """For the crawler: call before every page."""

    def check() -> None:
        with session_scope(factory) as s:
            stmt = select(CrawlRun.status).where(CrawlRun.run_id == run_id)
            if s.execute(stmt).scalar_one_or_none() in ENDED:
                raise RunStoppedError(run_id)

    return check


def settle(factory: sessionmaker[Session], conn: Redis, run_id: str) -> RunStatus | None:
    """Move the run on if nobody is busy with it any more. Returns the new state if it
    changed; exactly one caller sees each change."""
    searching = is_locked(conn, discovery_lock_name(run_id))
    with session_scope(factory) as s:
        runs = RunRepo(s)
        run = runs.lock(run_id)
        if run is None or runs.running_count(run_id):
            return None
        after = None
        if run.status == RunStatus.PAUSING.value and not searching:
            after = RunStatus.PAUSED
        elif run.status == RunStatus.STOPPING.value and not searching:
            _close_items(s, run_id)
            after = RunStatus.STOPPED
        elif (
            run.status in (RunStatus.RUNNING.value, RunStatus.QUEUED.value)
            and run.phase == RunPhase.CRAWL.value
            and not runs.unfinished_count(run_id)
        ):
            after = RunStatus.COMPLETED
        if after is not None:
            runs.set_status(run, after)
            log.info("run.state", run_id=run_id, state=after.value)
    if after in (RunStatus.COMPLETED, RunStatus.STOPPED):
        run_ended(factory, conn, run_id)
    return after


def _close_items(s: Session, run_id: str) -> None:
    s.execute(
        update(RunItem)
        .where(RunItem.run_id == run_id, RunItem.state.in_(UNFINISHED_STATES))
        .values(state=ItemState.STOPPED.value, updated_at=utcnow())
    )
