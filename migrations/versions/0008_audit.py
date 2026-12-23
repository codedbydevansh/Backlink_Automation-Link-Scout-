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
    "search_queries": [
        sa.Column("state", sa.String(10), nullable=False, server_default="done"),
        sa.Column("cycle", sa.String(7)),
    ],
    "websites": [sa.Column("found_url", sa.Text())],
    "sample_articles": [
        sa.Column("guest_sign", sa.String(30)),
        sa.Column("noindex", sa.Boolean(), nullable=False, server_default=sa.false()),
    ],
    "link_policies": [
        *(
            sa.Column(name, sa.Integer(), nullable=False, server_default="0")
            for name in (
                "guest_articles",
                "bio_dofollow",
                "bio_nofollow",
                "body_dofollow",
                "body_nofollow",
            )
        ),
        sa.Column("newest_article", sa.DateTime(timezone=True)),
        sa.Column("weak_evidence", sa.String(60)),
    ],
}

_STATED = "'dofollow', 'nofollow', {}'sponsored', 'ugc', 'not_mentioned'"


def _allow_stated(values: str) -> None:
    with op.batch_alter_table("link_policies", schema=None) as b:
        b.drop_constraint(op.f("ck_link_policies_stated_policy"), type_="check")
    with op.batch_alter_table("link_policies", schema=None) as b:
        b.create_check_constraint(
            op.f("ck_link_policies_stated_policy"), f"stated_policy IN ({values})"
        )


def upgrade() -> None:
    _allow_stated(_STATED.format("'mixed', "))
    for table, columns in _COLUMNS.items():
        with op.batch_alter_table(table, schema=None) as b:
            for column in columns:
                b.add_column(column.copy())
        with op.batch_alter_table(table, schema=None) as b:
            for column in columns:
                if column.server_default is not None:
                    b.alter_column(column.name, server_default=None)
    with op.batch_alter_table("search_queries", schema=None) as b:
        b.create_check_constraint(
            op.f("ck_search_queries_state"), "state IN ('sent', 'done', 'no_answer')"
        )
        b.create_index(
            "uq_search_queries_cycle", ["provider", "cycle", "page", "query"], unique=True
        )


def downgrade() -> None:
    op.execute(
        "UPDATE link_policies SET stated_policy = 'not_mentioned' WHERE stated_policy = 'mixed'"
    )
    _allow_stated(_STATED.format(""))
    with op.batch_alter_table("search_queries", schema=None) as b:
        b.drop_index("uq_search_queries_cycle")
        b.drop_constraint(op.f("ck_search_queries_state"), type_="check")
    for table, columns in _COLUMNS.items():
        with op.batch_alter_table(table, schema=None) as b:
            for column in reversed(columns):
                b.drop_column(column.name)
