"""numbers about a site from outside sources: traffic, backlinks, domain age

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-28 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "site_numbers",
        sa.Column("website_id", sa.Integer(), nullable=False),
        *(
            sa.Column(name, sa.BigInteger())
            for name in ("traffic", "keywords", "backlinks", "linking_sites")
        ),
        sa.Column("link_rank", sa.Integer()),
        sa.Column("spam_score", sa.Integer()),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("registered_on", sa.Date()),
        sa.Column("age_checked_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name=op.f("fk_site_numbers_website_id_websites"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("website_id", name=op.f("pk_site_numbers")),
    )


def downgrade() -> None:
    op.drop_table("site_numbers")
