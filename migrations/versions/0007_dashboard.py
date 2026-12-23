"""dashboard: run states, separate automatic and manual labels, audit log, settings

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-23 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW = "'queued', 'running', 'pausing', 'paused', 'stopping', 'stopped', 'completed', 'failed'"
_ACTIVE = "status IN ('queued', 'running', 'pausing', 'paused', 'stopping')"
_ITEMS = "'pending', 'running', 'retrying', 'done', 'dead'"
_LABELS = "'dofollow', 'nofollow', 'mixed', 'unknown'"


def _drop_defaults(table: str, *columns: str) -> None:
    with op.batch_alter_table(table, schema=None) as b:
        for name in columns:
            b.alter_column(name, server_default=None)


def upgrade() -> None:
    ts = sa.DateTime(timezone=True)
    now = sa.text("CURRENT_TIMESTAMP")
    with op.batch_alter_table("crawl_runs", schema=None) as b:
        b.drop_constraint(op.f("ck_crawl_runs_status"), type_="check")
        b.add_column(sa.Column("phase", sa.String(20), nullable=False, server_default="crawl"))
        b.add_column(sa.Column("source", sa.String(20), nullable=False, server_default="cli"))
        b.add_column(sa.Column("requested_by", sa.String(100)))
        b.add_column(sa.Column("niches", sa.JSON()))
        b.add_column(sa.Column("pages", sa.Integer(), nullable=False, server_default="0"))
        b.add_column(sa.Column("site_limit", sa.Integer()))
        for name in ("searches_planned", "searches_used"):
            b.add_column(sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
        b.add_column(sa.Column("cost_usd", sa.Float(), nullable=False, server_default="0"))
        b.add_column(sa.Column("message", sa.Text()))
        b.add_column(sa.Column("state_changed_at", ts, nullable=False, server_default=now))
    op.execute("UPDATE crawl_runs SET status = 'completed' WHERE status = 'finished'")
    # more than one open run was possible before: only the newest may stay open
    op.execute(
        "UPDATE crawl_runs SET status = 'stopped' WHERE status = 'running' AND started_at < "
        "(SELECT max(started_at) FROM crawl_runs WHERE status = 'running')"
    )
    op.execute("UPDATE crawl_runs SET state_changed_at = coalesce(finished_at, started_at)")
    with op.batch_alter_table("crawl_runs", schema=None) as b:
        b.create_check_constraint(op.f("ck_crawl_runs_status"), f"status IN ({_NEW})")
        b.create_check_constraint(op.f("ck_crawl_runs_phase"), "phase IN ('discovery', 'crawl')")
    _drop_defaults(
        "crawl_runs", "phase", "source", "pages", "searches_planned", "searches_used",
        "cost_usd", "state_changed_at",
    )  # fmt: skip
    op.create_index(
        "uq_crawl_runs_one_active",
        "crawl_runs",
        [sa.text("(1)")],
        unique=True,
        postgresql_where=sa.text(_ACTIVE),
        sqlite_where=sa.text(_ACTIVE),
    )
    with op.batch_alter_table("run_items", schema=None) as b:
        b.drop_constraint(op.f("ck_run_items_state"), type_="check")
        b.create_check_constraint(op.f("ck_run_items_state"), f"state IN ({_ITEMS}, 'stopped')")
        b.add_column(sa.Column("outcome", sa.String(20)))
    op.execute(
        "UPDATE run_items SET outcome = CASE WHEN state = 'dead' THEN 'failed' ELSE "
        "(SELECT status FROM websites WHERE websites.id = run_items.website_id) END "
        "WHERE state IN ('done', 'dead')"
    )
    op.create_index("ix_crawl_log_run", "crawl_log", ["run_id", "id"])

    with op.batch_alter_table("link_policies", schema=None) as b:
        b.add_column(sa.Column("auto_label", sa.String(20)))
        b.add_column(sa.Column("auto_confidence", sa.Float()))
        b.add_column(sa.Column("manual_label", sa.String(20)))
        b.add_column(sa.Column("manual_by", sa.String(100)))
    # a reviewed row holds the person's label; what the classifier had said is not known
    op.execute(
        "UPDATE link_policies SET auto_label = final_label, auto_confidence = confidence "
        "WHERE reviewed_at IS NULL"
    )
    op.execute(
        "UPDATE link_policies SET manual_label = final_label, manual_by = 'cli' "
        "WHERE reviewed_at IS NOT NULL"
    )
    # every doubtful site is flagged now, also those stored before that rule
    op.execute(
        "UPDATE link_policies SET needs_review = (confidence < 0.6) "
        "WHERE reviewed_at IS NULL AND NOT needs_review"
    )
    with op.batch_alter_table("link_policies", schema=None) as b:
        for name in ("auto_label", "manual_label"):
            b.create_check_constraint(op.f(f"ck_link_policies_{name}"), f"{name} IN ({_LABELS})")

    with op.batch_alter_table("websites", schema=None) as b:
        b.add_column(sa.Column("excluded", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.create_index(b.f("ix_websites_last_crawled"), ["last_crawled"], unique=False)
    _drop_defaults("websites", "excluded")

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("at", ts, nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("target_type", sa.String(20), nullable=False),
        sa.Column("target_id", sa.String(64), nullable=False),
        sa.Column("old", sa.JSON()),
        sa.Column("new", sa.JSON()),
        sa.Column("note", sa.Text()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(op.f("ix_audit_log_at"), "audit_log", ["at"])
    op.create_index("ix_audit_log_target", "audit_log", ["target_type", "target_id"])
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(50), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", ts, nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_app_settings")),
    )
    op.create_table(
        "saved_views",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("created_at", ts, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_saved_views")),
        sa.UniqueConstraint("name", name=op.f("uq_saved_views_name")),
    )
    op.create_table(
        "worker_heartbeats",
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("hostname", sa.String(255)),
        sa.Column("seen_at", ts, nullable=False),
        sa.Column("current_domain", sa.String(253)),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_worker_heartbeats")),
    )


def downgrade() -> None:
    for table in ("worker_heartbeats", "saved_views", "app_settings", "audit_log"):
        op.drop_table(table)
    with op.batch_alter_table("websites", schema=None) as b:
        b.drop_index(b.f("ix_websites_last_crawled"))
        b.drop_column("excluded")
    with op.batch_alter_table("link_policies", schema=None) as b:
        for name in ("auto_label", "manual_label"):
            b.drop_constraint(op.f(f"ck_link_policies_{name}"), type_="check")
        for name in ("manual_by", "manual_label", "auto_confidence", "auto_label"):
            b.drop_column(name)
    op.drop_index("ix_crawl_log_run", table_name="crawl_log")
    op.execute("UPDATE run_items SET state = 'pending' WHERE state = 'stopped'")
    with op.batch_alter_table("run_items", schema=None) as b:
        b.drop_column("outcome")
        b.drop_constraint(op.f("ck_run_items_state"), type_="check")
        b.create_check_constraint(op.f("ck_run_items_state"), f"state IN ({_ITEMS})")
    op.drop_index("uq_crawl_runs_one_active", table_name="crawl_runs")
    with op.batch_alter_table("crawl_runs", schema=None) as b:
        b.drop_constraint(op.f("ck_crawl_runs_phase"), type_="check")
        b.drop_constraint(op.f("ck_crawl_runs_status"), type_="check")
    op.execute("UPDATE crawl_runs SET status = 'finished' WHERE status IN ('completed', 'stopped')")
    op.execute("UPDATE crawl_runs SET status = 'running' WHERE status <> 'finished'")
    with op.batch_alter_table("crawl_runs", schema=None) as b:
        b.create_check_constraint(op.f("ck_crawl_runs_status"), "status IN ('running', 'finished')")
        for name in (
            "state_changed_at", "message", "cost_usd", "searches_used", "searches_planned",
            "site_limit", "pages", "niches", "requested_by", "source", "phase",
        ):  # fmt: skip
            b.drop_column(name)
