"""audit fixes: guest articles

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-24 01:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# table -> columns; a server default fills the rows that exist and is then removed
_COLUMNS: dict[str, list[sa.Column]] = {
    "sample_articles": [sa.Column("guest_sign", sa.String(30))],
    "link_policies": [
        sa.Column("guest_articles", sa.Integer(), nullable=False, server_default="0"),
    ],
}


def upgrade() -> None:
    for table, columns in _COLUMNS.items():
        with op.batch_alter_table(table, schema=None) as b:
            for column in columns:
                b.add_column(column.copy())
        with op.batch_alter_table(table, schema=None) as b:
            for column in columns:
                if column.server_default is not None:
                    b.alter_column(column.name, server_default=None)


def downgrade() -> None:
    for table, columns in _COLUMNS.items():
        with op.batch_alter_table(table, schema=None) as b:
            for column in reversed(columns):
                b.drop_column(column.name)
