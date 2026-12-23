"""The audit log: every change made by a person or a schedule."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from prospector.storage.models import AuditLog
from prospector.storage.repositories import clean_text

DEFAULT_ACTOR = "cli"


def record(
    session: Session,
    actor: str,
    action: str,
    target_type: str,
    target_id: object,
    *,
    old: dict[str, Any] | None = None,
    new: dict[str, Any] | None = None,
    note: str | None = None,
) -> AuditLog:
    row = AuditLog(
        actor=clean_text(actor)[:100] or DEFAULT_ACTOR,
        action=action,
        target_type=target_type,
        target_id=str(target_id)[:64],
        old=clean_text(old),
        new=clean_text(new),
        note=clean_text(note),
    )
    session.add(row)
    session.flush()
    return row


def for_target(session: Session, target_type: str, target_id: object) -> list[AuditLog]:
    stmt = (
        select(AuditLog)
        .where(AuditLog.target_type == target_type, AuditLog.target_id == str(target_id))
        .order_by(AuditLog.id.desc())
    )
    return list(session.execute(stmt).scalars())
