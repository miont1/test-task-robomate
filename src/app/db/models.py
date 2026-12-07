"""SQLAlchemy 2.0 ORM models for leads, scrape runs, and notification logs."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _utc_now() -> datetime:
    """Return timezone-aware current UTC timestamp."""
    return datetime.now(UTC)


def _enum_column(enum_cls: type[StrEnum], length: int = 32) -> SAEnum:
    """Create a portable non-native enum column compatible with PostgreSQL and SQLite."""
    return SAEnum(
        enum_cls,
        native_enum=False,
        create_constraint=True,
        length=length,
        values_callable=lambda cls: [member.value for member in cls],
    )


class ProcessingStatus(StrEnum):
    """Pipeline outcome for an ingested post."""

    FILTERED_OUT = "filtered_out"
    QUALIFIED = "qualified"
    LLM_ERROR = "llm_error"


class CRMStatus(StrEnum):
    """Sales workflow status managed from the mini-CRM dashboard."""

    NEW = "new"
    CONTACTED = "contacted"
    REJECTED = "rejected"


class RunTrigger(StrEnum):
    """How a pipeline run was initiated."""

    MANUAL = "manual"
    SCHEDULED = "scheduled"


class RunStatus(StrEnum):
    """Lifecycle status of a pipeline execution."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class NotificationStatus(StrEnum):
    """Delivery state for a single hot-lead notification attempt."""

    SENT = "sent"
    FAILED = "failed"


class ScrapeRun(Base):
    """Execution metrics and audit trail for each pipeline run."""

    __tablename__ = "scrape_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trigger: Mapped[RunTrigger] = mapped_column(_enum_column(RunTrigger), nullable=False)
    status: Mapped[RunStatus] = mapped_column(
        _enum_column(RunStatus),
        nullable=False,
        default=RunStatus.RUNNING,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    fetched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_posts_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pre_filtered_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    budget_deferred_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    qualified_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hot_leads_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    notified_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    leads: Mapped[list[Lead]] = relationship(back_populates="scrape_run")


class Lead(Base):
    """Persisted post (both filtered noise and LLM-qualified B2B leads)."""

    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_leads_source_external_id"),
        CheckConstraint("score IS NULL OR (score >= 1 AND score <= 10)", name="score_range"),
        Index("ix_leads_processing_score", "processing_status", "score"),
        Index("ix_leads_crm_status", "crm_status"),
        Index("ix_leads_source", "source"),
        Index("ix_leads_published_at", "published_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_channel: Mapped[str | None] = mapped_column(String(120), nullable=True)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    author: Mapped[str | None] = mapped_column(String(150), nullable=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")

    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )

    processing_status: Mapped[ProcessingStatus] = mapped_column(
        _enum_column(ProcessingStatus),
        nullable=False,
    )
    filter_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)

    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pain_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    budget_stage_estimate: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pitch_draft: Mapped[str | None] = mapped_column(Text, nullable=True)
    qualification_reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(100), nullable=True)

    crm_status: Mapped[CRMStatus] = mapped_column(
        _enum_column(CRMStatus),
        nullable=False,
        default=CRMStatus.NEW,
    )
    raw_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    scrape_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("scrape_runs.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    scrape_run: Mapped[ScrapeRun | None] = relationship(back_populates="leads")
    notifications: Mapped[list[NotificationLog]] = relationship(
        back_populates="lead",
        cascade="all, delete-orphan",
    )


class NotificationLog(Base):
    """Idempotency and audit record for external hot-lead notifications."""

    __tablename__ = "notification_logs"
    __table_args__ = (
        UniqueConstraint("lead_id", "channel", name="uq_notification_logs_lead_channel"),
        Index("ix_notification_logs_channel_status", "channel", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lead_id: Mapped[int] = mapped_column(
        ForeignKey("leads.id", ondelete="CASCADE"),
        nullable=False,
    )
    channel: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[NotificationStatus] = mapped_column(
        _enum_column(NotificationStatus),
        nullable=False,
    )
    external_record_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )

    lead: Mapped[Lead] = relationship(back_populates="notifications")
