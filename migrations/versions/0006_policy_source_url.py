"""link policy source url

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22 22:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("link_policies", schema=None) as batch_op:
        batch_op.add_column(sa.Column("stated_source_url", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("link_policies", schema=None) as batch_op:
        batch_op.drop_column("stated_source_url")
