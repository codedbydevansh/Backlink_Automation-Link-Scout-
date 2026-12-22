"""Duplicate check over every table that holds facts (not over the append-only logs)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from prospector.storage.models import (
    Base,
    Contact,
    DeadLetter,
    GuestPostPage,
    LinkPolicy,
    RunItem,
    SampleArticle,
    SearchQuery,
    Website,
)

# table -> the columns that identify one real-world fact. Case, a trailing slash, http or
# https and "www." do not make a second fact, so they are ignored: the database constraints
# alone would not see that.
_NATURAL_KEYS: dict[type[Base], tuple[str, ...]] = {
    Website: ("domain",),
    GuestPostPage: ("website_id", "url"),
    LinkPolicy: ("website_id",),
    Contact: ("website_id", "type", "value"),
    SampleArticle: ("website_id", "url"),
    DeadLetter: ("website_id",),
    RunItem: ("run_id", "website_id"),
    SearchQuery: ("query", "provider", "page", "run_at"),
}


def _key(model: type[Base], name: str):
    column = getattr(model, name)
    if name in ("domain", "url", "value"):
        key = func.rtrim(func.lower(column), "/")
        for prefix in ("https://", "http://", "://www."):
            key = func.replace(key, prefix, "://")
        return key
    return column


def duplicate_rows(session: Session) -> dict[str, int]:
    """Table name -> number of surplus rows (0 everywhere = no duplicates)."""
    out = {}
    for model, columns in _NATURAL_KEYS.items():
        keys = [_key(model, c) for c in columns]
        groups = select(func.count().label("n")).select_from(model).group_by(*keys).subquery()
        surplus = select(func.coalesce(func.sum(groups.c.n - 1), 0))
        out[model.__tablename__] = int(session.execute(surplus).scalar_one())
    return out


def row_counts(session: Session) -> dict[str, int]:
    return {
        model.__tablename__: session.execute(select(func.count()).select_from(model)).scalar_one()
        for model in _NATURAL_KEYS
    }
