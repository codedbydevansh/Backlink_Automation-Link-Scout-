"""marketplace: category and shortlist

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-28 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FLAGS = ("category_by_hand", "shortlisted")


def upgrade() -> None:
    with op.batch_alter_table("websites", schema=None) as b:
        b.add_column(sa.Column("category", sa.String(40)))
        for name in _FLAGS:
            b.add_column(sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))
        b.create_index(op.f("ix_websites_category"), ["category"])
    with op.batch_alter_table("websites", schema=None) as b:
        for name in _FLAGS:
            b.alter_column(name, server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("websites", schema=None) as b:
        b.drop_index(op.f("ix_websites_category"))
        for name in ("category", *_FLAGS):
            b.drop_column(name)
