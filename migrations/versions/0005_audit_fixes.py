"""audit fixes: raw link counts, per-domain counts, search paging, per-run page cap

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22 21:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COUNTS = {
    "link_policies": ("raw_dofollow", "raw_nofollow"),
    "sample_articles": ("dofollow_domains", "nofollow_domains"),
}


def upgrade() -> None:
    # server defaults only while the columns are added, so existing rows get a value
    for table, columns in _COUNTS.items():
        with op.batch_alter_table(table, schema=None) as batch_op:
            for name in columns:
                batch_op.add_column(
                    sa.Column(name, sa.Integer(), nullable=False, server_default="0")
                )
        with op.batch_alter_table(table, schema=None) as batch_op:
            for name in columns:
                batch_op.alter_column(name, server_default=None)
    with op.batch_alter_table("search_queries", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("has_more", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    # rows from before this migration: a full page (10 results) had a next page
    op.execute(sa.text("UPDATE search_queries SET has_more = (results_count >= 10)"))
    with op.batch_alter_table("search_queries", schema=None) as batch_op:
        batch_op.alter_column("has_more", server_default=None)
    with op.batch_alter_table("crawl_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("max_pages", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("save_pages", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    with op.batch_alter_table("crawl_runs", schema=None) as batch_op:
        batch_op.alter_column("save_pages", server_default=None)
    # 401/403 used to be "blocked"; now it is "skipped" (never retried automatically)
    op.execute(
        sa.text(
            "UPDATE websites SET status = 'skipped' "
            "WHERE status = 'blocked' AND http_status IN (401, 403)"
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("crawl_runs", schema=None) as batch_op:
        batch_op.drop_column("save_pages")
        batch_op.drop_column("max_pages")
    with op.batch_alter_table("search_queries", schema=None) as batch_op:
        batch_op.drop_column("has_more")
    for table, columns in _COUNTS.items():
        with op.batch_alter_table(table, schema=None) as batch_op:
            for name in columns:
                batch_op.drop_column(name)
