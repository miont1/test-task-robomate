"""Initial schema for scrape_runs, leads, and notification_logs.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-07 10:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create initial tables, constraints, and indexes."""
    op.create_table(
        "scrape_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "trigger",
            sa.Enum("manual", "scheduled", name="runtrigger", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "running",
                "completed",
                "failed",
                name="runstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fetched_count", sa.Integer(), nullable=False),
        sa.Column("new_posts_count", sa.Integer(), nullable=False),
        sa.Column("pre_filtered_count", sa.Integer(), nullable=False),
        sa.Column("budget_deferred_count", sa.Integer(), nullable=False),
        sa.Column("qualified_count", sa.Integer(), nullable=False),
        sa.Column("hot_leads_count", sa.Integer(), nullable=False),
        sa.Column("notified_count", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_scrape_runs"),
    )
    op.create_index("ix_scrape_runs_started_at", "scrape_runs", ["started_at"], unique=False)

    op.create_table(
        "leads",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("source_channel", sa.String(length=120), nullable=True),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column("url", sa.String(length=1024), nullable=False),
        sa.Column("author", sa.String(length=150), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "processing_status",
            sa.Enum(
                "filtered_out",
                "qualified",
                "llm_error",
                name="processingstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("filter_reason", sa.String(length=255), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("pain_summary", sa.Text(), nullable=True),
        sa.Column("budget_stage_estimate", sa.String(length=255), nullable=True),
        sa.Column("pitch_draft", sa.Text(), nullable=True),
        sa.Column("qualification_reasoning", sa.Text(), nullable=True),
        sa.Column("llm_model", sa.String(length=100), nullable=True),
        sa.Column(
            "crm_status",
            sa.Enum(
                "new",
                "contacted",
                "rejected",
                name="crmstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("raw_metadata", sa.JSON(), nullable=True),
        sa.Column("scrape_run_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "score IS NULL OR (score >= 1 AND score <= 10)",
            name="score_range",
        ),
        sa.ForeignKeyConstraint(
            ["scrape_run_id"],
            ["scrape_runs.id"],
            name="fk_leads_scrape_run_id_scrape_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_leads"),
        sa.UniqueConstraint("source", "external_id", name="uq_leads_source_external_id"),
    )
    op.create_index("ix_leads_crm_status", "leads", ["crm_status"], unique=False)
    op.create_index(
        "ix_leads_processing_score",
        "leads",
        ["processing_status", "score"],
        unique=False,
    )
    op.create_index("ix_leads_published_at", "leads", ["published_at"], unique=False)
    op.create_index("ix_leads_source", "leads", ["source"], unique=False)

    op.create_table(
        "notification_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("lead_id", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=50), nullable=False),
        sa.Column(
            "status",
            sa.Enum("sent", "failed", name="notificationstatus", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column("external_record_id", sa.String(length=255), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["lead_id"],
            ["leads.id"],
            name="fk_notification_logs_lead_id_leads",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_notification_logs"),
        sa.UniqueConstraint("lead_id", "channel", name="uq_notification_logs_lead_channel"),
    )
    op.create_index(
        "ix_notification_logs_channel_status",
        "notification_logs",
        ["channel", "status"],
        unique=False,
    )


def downgrade() -> None:
    """Drop initial tables and indexes in reverse dependency order."""
    op.drop_index("ix_notification_logs_channel_status", table_name="notification_logs")
    op.drop_table("notification_logs")

    op.drop_index("ix_leads_source", table_name="leads")
    op.drop_index("ix_leads_published_at", table_name="leads")
    op.drop_index("ix_leads_processing_score", table_name="leads")
    op.drop_index("ix_leads_crm_status", table_name="leads")
    op.drop_table("leads")

    op.drop_index("ix_scrape_runs_started_at", table_name="scrape_runs")
    op.drop_table("scrape_runs")
