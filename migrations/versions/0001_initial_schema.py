"""initial schema: websites, guest_post_pages, link_policies, contacts,
sample_articles, crawl_log, search_queries

Revision ID: 0001
Revises:
Create Date: 2026-12-21 20:47:41.683683
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "search_queries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("results_count", sa.Integer(), nullable=False),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_search_queries")),
    )
    with op.batch_alter_table("search_queries", schema=None) as batch_op:
        batch_op.create_index(
            "ix_search_queries_lookup", ["query", "provider", "page", "run_at"], unique=False
        )

    op.create_table(
        "websites",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("site_name", sa.String(length=300), nullable=True),
        sa.Column("niche", sa.String(length=100), nullable=True),
        sa.Column("language", sa.String(length=20), nullable=True),
        sa.Column("country", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("skip_reason", sa.Text(), nullable=True),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_crawled", sa.DateTime(timezone=True), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('new', 'crawled', 'failed', 'blocked', 'skipped')",
            name=op.f("ck_websites_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_websites")),
        sa.UniqueConstraint("domain", name=op.f("uq_websites_domain")),
    )
    with op.batch_alter_table("websites", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_websites_niche"), ["niche"], unique=False)
        batch_op.create_index(batch_op.f("ix_websites_status"), ["status"], unique=False)

    op.create_table(
        "contacts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("website_id", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(length=20), nullable=False),
        sa.Column("value", sa.String(length=500), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "type IN ('email', 'form', 'social', 'editor')", name=op.f("ck_contacts_type")
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name=op.f("fk_contacts_website_id_websites"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contacts")),
        sa.UniqueConstraint(
            "website_id", "type", "value", name=op.f("uq_contacts_website_id_type_value")
        ),
    )
    op.create_table(
        "crawl_log",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("website_id", sa.Integer(), nullable=True),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column("stage", sa.String(length=50), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name=op.f("fk_crawl_log_website_id_websites"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_crawl_log")),
    )
    with op.batch_alter_table("crawl_log", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_crawl_log_run_id"), ["run_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_crawl_log_website_id"), ["website_id"], unique=False)

    op.create_table(
        "guest_post_pages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("website_id", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("guidelines_summary", sa.Text(), nullable=True),
        sa.Column("accepted_topics", sa.JSON(), nullable=True),
        sa.Column("word_count_rule", sa.String(length=200), nullable=True),
        sa.Column("pricing", sa.String(length=20), nullable=False),
        sa.Column("pricing_source_text", sa.Text(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "pricing IN ('free', 'paid', 'sponsored', 'not_stated')",
            name=op.f("ck_guest_post_pages_pricing"),
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name=op.f("fk_guest_post_pages_website_id_websites"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_guest_post_pages")),
        sa.UniqueConstraint("website_id", "url", name=op.f("uq_guest_post_pages_website_id_url")),
    )
    op.create_table(
        "link_policies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("website_id", sa.Integer(), nullable=False),
        sa.Column("stated_policy", sa.String(length=20), nullable=False),
        sa.Column("stated_evidence", sa.Text(), nullable=True),
        sa.Column("observed_dofollow", sa.Integer(), nullable=False),
        sa.Column("observed_nofollow", sa.Integer(), nullable=False),
        sa.Column("observed_ratio", sa.Float(), nullable=True),
        sa.Column("final_label", sa.String(length=20), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("needs_review", sa.Boolean(), nullable=False),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("classified_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "final_label IN ('dofollow', 'nofollow', 'mixed', 'unknown')",
            name=op.f("ck_link_policies_final_label"),
        ),
        sa.CheckConstraint(
            "stated_policy IN ('dofollow', 'nofollow', 'sponsored', 'ugc', 'not_mentioned')",
            name=op.f("ck_link_policies_stated_policy"),
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name=op.f("ck_link_policies_confidence_range")
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name=op.f("fk_link_policies_website_id_websites"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_link_policies")),
        sa.UniqueConstraint("website_id", name=op.f("uq_link_policies_website_id")),
    )
    with op.batch_alter_table("link_policies", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_link_policies_final_label"), ["final_label"], unique=False
        )

    op.create_table(
        "sample_articles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("website_id", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outbound_links", sa.Integer(), nullable=False),
        sa.Column("dofollow_links", sa.Integer(), nullable=False),
        sa.Column("nofollow_links", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name=op.f("fk_sample_articles_website_id_websites"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sample_articles")),
        sa.UniqueConstraint("website_id", "url", name=op.f("uq_sample_articles_website_id_url")),
    )


def downgrade() -> None:
    op.drop_table("sample_articles")
    with op.batch_alter_table("link_policies", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_link_policies_final_label"))

    op.drop_table("link_policies")
    op.drop_table("guest_post_pages")
    with op.batch_alter_table("crawl_log", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_crawl_log_website_id"))
        batch_op.drop_index(batch_op.f("ix_crawl_log_run_id"))

    op.drop_table("crawl_log")
    op.drop_table("contacts")
    with op.batch_alter_table("websites", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_websites_status"))
        batch_op.drop_index(batch_op.f("ix_websites_niche"))

    op.drop_table("websites")
    with op.batch_alter_table("search_queries", schema=None) as batch_op:
        batch_op.drop_index("ix_search_queries_lookup")

    op.drop_table("search_queries")
