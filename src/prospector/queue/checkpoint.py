"""Run checkpoints in the database (durable even if Redis is flushed).

Every run has a ``run_id`` and one ``run_items`` row per domain. ``run --resume``
re-enqueues the items that are not ``done``/``dead``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from prospector.storage.models import (
    UNFINISHED_STATES,
    CrawlRun,
    ItemState,
    RunItem,
    RunStatus,
    Website,
    utcnow,
)
from prospector.storage.repositories import upsert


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

    def latest_unfinished(self) -> CrawlRun | None:
        stmt = (
            select(CrawlRun)
            .where(CrawlRun.status == RunStatus.RUNNING.value)
            .order_by(CrawlRun.started_at.desc())
            .limit(1)
        )
        return self.s.execute(stmt).scalar_one_or_none()

    def mark_finished(self, run_id: str, now: datetime | None = None) -> None:
        self.s.execute(
            update(CrawlRun)
            .where(CrawlRun.run_id == run_id)
            .values(status=RunStatus.FINISHED.value, finished_at=now or utcnow())
        )

    def finish_if_done(self, run_id: str, now: datetime | None = None) -> bool:
        """Close the run when no item is left pending/running/retrying."""
        remaining = self.s.execute(
            select(func.count())
            .select_from(RunItem)
            .where(RunItem.run_id == run_id, RunItem.state.in_(UNFINISHED_STATES))
        ).scalar_one()
        run = self.get(run_id)
        if remaining or run is None:
            return False
        if run.status != RunStatus.FINISHED.value:
            self.mark_finished(run_id, now)
        return True

    def close_if_done(self, run_id: str, now: datetime | None = None) -> bool:
        """Like finish_if_done, but True only for the caller that actually closed the run
        (an atomic running -> finished update), so "run finished" fires exactly once."""
        remaining = self.s.execute(
            select(func.count())
            .select_from(RunItem)
            .where(RunItem.run_id == run_id, RunItem.state.in_(UNFINISHED_STATES))
        ).scalar_one()
        if remaining:
            return False
        result = self.s.execute(
            update(CrawlRun)
            .where(CrawlRun.run_id == run_id, CrawlRun.status == RunStatus.RUNNING.value)
            .values(status=RunStatus.FINISHED.value, finished_at=now or utcnow())
        )
        return result.rowcount == 1

    # --------------------------------------------------------------- items

    def add_items(self, run_id: str, website_ids: Iterable[int]) -> int:
        n = 0
        for wid in website_ids:
            upsert(
                self.s,
                RunItem,
                {"run_id": run_id, "website_id": wid, "state": ItemState.PENDING.value},
                ["run_id", "website_id"],
                update_cols=[],
            )
            n += 1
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
        bump_attempt: bool = False,
    ) -> None:
        values: dict = {"state": ItemState(state).value, "updated_at": utcnow()}
        if error is not None:
            values["last_error"] = error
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
