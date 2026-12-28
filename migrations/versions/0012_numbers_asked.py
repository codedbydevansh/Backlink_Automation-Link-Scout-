"""when each kind of number about a site was bought

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-28 20:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("site_numbers", sa.Column("asked", sa.JSON()))


def downgrade() -> None:
    with op.batch_alter_table("site_numbers") as batch:
        batch.drop_column("asked")
