"""Run checkpoints in the database (durable even if Redis is flushed).

Every run has a ``run_id`` and one ``run_items`` row per domain. ``run --resume``
re-enqueues the items that are not ``done``/``dead``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from prospector.storage.models import (
    ACTIVE_RUN_STATES,
    UNFINISHED_STATES,
    CrawlRun,
    ItemState,
    RunItem,
    RunPhase,
    RunStatus,
    Website,
    utcnow,
)


def new_run_id(now: datetime | None = None) -> str:
    now = now or utcnow()
    return f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"


class RunRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    # ---------------------------------------------------------------- runs

    def create(self, run_id: str | None = None) -> CrawlRun:
        run = CrawlRun(run_id=run_id or new_run_id(), status=RunStatus.RUNNING.value)
        self.s.add(run)
        self.s.flush()
        return run

    def get(self, run_id: str) -> CrawlRun | None:
        return self.s.get(CrawlRun, run_id, populate_existing=True)

    def lock(self, run_id: str) -> CrawlRun | None:
        """The run, locked until the transaction ends (PostgreSQL). Everything that reads the
        state and then acts on it goes through here, so two workers cannot disagree."""
        stmt = select(CrawlRun).where(CrawlRun.run_id == run_id).with_for_update()
        return self.s.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()

    def active(self) -> CrawlRun | None:
        """The one run that is not over yet, if any."""
        stmt = select(CrawlRun).where(CrawlRun.status.in_(ACTIVE_RUN_STATES))
        return self.s.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()

    def latest_unfinished(self) -> CrawlRun | None:
        """The active run, else the newest one that failed and could still be resumed."""
        if (run := self.active()) is not None:
            return run
        newest = self.s.execute(
            select(CrawlRun).order_by(CrawlRun.started_at.desc()).limit(1)
        ).scalar_one_or_none()
        failed = newest is not None and newest.status == RunStatus.FAILED.value
        return newest if failed else None

    def set_status(
        self,
        run: CrawlRun,
        status: RunStatus,
        *,
        message: str | None = None,
        now: datetime | None = None,
    ) -> None:
        now = now or utcnow()
        run.status, run.state_changed_at = status.value, now
        if message is not None:
            run.message = message
        over = status in (RunStatus.COMPLETED, RunStatus.STOPPED, RunStatus.FAILED)
        run.finished_at = now if over else None
        self.s.flush()

    def unfinished_count(self, run_id: str) -> int:
        return self._count(run_id, UNFINISHED_STATES)

    def running_count(self, run_id: str) -> int:
        return self._count(run_id, (ItemState.RUNNING.value,))

    def _count(self, run_id: str, states: Iterable[str]) -> int:
        stmt = (
            select(func.count())
            .select_from(RunItem)
            .where(RunItem.run_id == run_id, RunItem.state.in_(states))
        )
        return self.s.execute(stmt).scalar_one()

    def finish_if_done(self, run_id: str, now: datetime | None = None) -> bool:
        """Complete a run that has nothing left to do; True if it is over."""
        run = self.lock(run_id)
        if run is None or self.unfinished_count(run_id):
            return False
        if run.status in ACTIVE_RUN_STATES and run.phase == RunPhase.DISCOVERY.value:
            return False  # no sites yet, but the search is still to come
        if run.status in ACTIVE_RUN_STATES:
            self.set_status(run, RunStatus.COMPLETED, now=now)
        return True

    # --------------------------------------------------------------- items

    def add_items(self, run_id: str, website_ids: Iterable[int]) -> int:
        ids = list(dict.fromkeys(website_ids))
        dialect = self.s.get_bind().dialect.name
        insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
        for start in range(0, len(ids), 1000):  # one statement for many sites, not one each
            rows = [
                {"run_id": run_id, "website_id": wid, "state": ItemState.PENDING.value}
                for wid in ids[start : start + 1000]
            ]
            stmt = insert(RunItem).on_conflict_do_nothing(index_elements=["run_id", "website_id"])
            self.s.execute(stmt, rows)
        n = len(ids)
        total = self.s.execute(
            select(func.count()).select_from(RunItem).where(RunItem.run_id == run_id)
        ).scalar_one()
        self.s.execute(update(CrawlRun).where(CrawlRun.run_id == run_id).values(total=total))
        return n

    def unfinished_items(self, run_id: str) -> list[tuple[int, str]]:
        """(website_id, domain) for items still to do."""
        stmt = (
            select(RunItem.website_id, Website.domain)
            .join(Website, Website.id == RunItem.website_id)
            .where(RunItem.run_id == run_id, RunItem.state.in_(UNFINISHED_STATES))
            .order_by(RunItem.id)
        )
        return [(wid, domain) for wid, domain in self.s.execute(stmt)]

    def set_item_state(
        self,
        run_id: str,
        website_id: int,
        state: ItemState | str,
        *,
        error: str | None = None,
        outcome: str | None = None,
        bump_attempt: bool = False,
    ) -> None:
        values: dict = {"state": ItemState(state).value, "updated_at": utcnow()}
        if error is not None:
            values["last_error"] = error
        if outcome is not None:
            values["outcome"] = outcome
        if bump_attempt:
            values["attempts"] = RunItem.attempts + 1
        self.s.execute(
            update(RunItem)
            .where(RunItem.run_id == run_id, RunItem.website_id == website_id)
            .values(**values)
        )

    def item(self, run_id: str, website_id: int) -> RunItem | None:
        stmt = select(RunItem).where(RunItem.run_id == run_id, RunItem.website_id == website_id)
        return self.s.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()

    def counts(self, run_id: str) -> dict[str, int]:
        stmt = (
            select(RunItem.state, func.count())
            .where(RunItem.run_id == run_id)
            .group_by(RunItem.state)
        )
        return {state: n for state, n in self.s.execute(stmt)}
