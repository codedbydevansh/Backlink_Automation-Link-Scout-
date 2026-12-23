"""Dead-letter queue: domains that failed ``crawl.max_retries`` times.

Kept in the database (``dead_letters``) rather than only in Redis, so a Redis restart
never loses the list. ``prospector retry-failed`` puts them back in the queue.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from prospector.queue.checkpoint import RunRepo
from prospector.storage.models import DeadLetter, ItemState, SiteStatus, Website, utcnow
from prospector.storage.repositories import upsert


class DeadLetterRepo:
    def __init__(self, session: Session) -> None:
        self.s = session

    def add(
        self,
        website_id: int,
        run_id: str | None,
        error: str,
        retry_count: int,
        now: datetime | None = None,
    ) -> None:
        """Move a domain to the DLQ: dead-letter row, item ``dead``, site ``failed``."""
        now = now or utcnow()
        error = error[:2000]
        upsert(
            self.s,
            DeadLetter,
            {
                "website_id": website_id,
                "run_id": run_id,
                "error": error,
                "retry_count": retry_count,
                "failed_at": now,
            },
            ["website_id"],
        )
        if run_id:
            RunRepo(self.s).set_item_state(
                run_id, website_id, ItemState.DEAD, error=error, outcome=SiteStatus.FAILED.value
            )
        # last_crawled is set so discovery does not immediately re-queue a failing site.
        self.s.execute(
            update(Website)
            .where(Website.id == website_id)
            .values(status=SiteStatus.FAILED.value, skip_reason=error[:1000], last_crawled=now)
        )

    def list(self, limit: int | None = None) -> list[tuple[DeadLetter, str]]:
        stmt = (
            select(DeadLetter, Website.domain)
            .join(Website, Website.id == DeadLetter.website_id)
            .order_by(DeadLetter.failed_at)
        )
        if limit:
            stmt = stmt.limit(limit)
        return [(dl, domain) for dl, domain in self.s.execute(stmt)]

    def remove(self, website_ids: Iterable[int]) -> None:
        ids = list(website_ids)
        if ids:
            for dl in self.s.execute(
                select(DeadLetter).where(DeadLetter.website_id.in_(ids))
            ).scalars():
                self.s.delete(dl)
            self.s.flush()

    def count(self) -> int:
        return self.s.execute(select(func.count()).select_from(DeadLetter)).scalar_one()
