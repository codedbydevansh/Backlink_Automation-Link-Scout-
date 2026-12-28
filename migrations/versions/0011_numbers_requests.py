"""what somebody approved to buy: numbers about sites, up to a sum

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-28 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "numbers_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(64)),
        sa.Column("site_ids", sa.JSON(), nullable=False),
        sa.Column("limit_usd", sa.Float(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("message", sa.Text()),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("requested_by", sa.String(100)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('waiting', 'queued', 'running', 'done', 'failed')",
            name=op.f("ck_numbers_requests_state"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["crawl_runs.run_id"],
            name=op.f("fk_numbers_requests_run_id_crawl_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_numbers_requests")),
    )
    op.create_index(op.f("ix_numbers_requests_run_id"), "numbers_requests", ["run_id"])


def downgrade() -> None:
    op.drop_table("numbers_requests")
