"""Pydantic v2 schemas for scrape run history, KPI stats, and health checks."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, computed_field

from app.db.models import RunStatus, RunTrigger


def _ensure_utc(value: datetime) -> datetime:
    """Normalize naive or offset datetimes into UTC for safe arithmetic."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class ScrapeRunRead(BaseModel):
    """Serialized pipeline execution metrics."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    trigger: RunTrigger
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None = None
    fetched_count: int
    new_posts_count: int
    pre_filtered_count: int
    budget_deferred_count: int
    qualified_count: int
    hot_leads_count: int
    notified_count: int
    error_count: int
    error_summary: str | None = None

    @computed_field
    @property
    def duration_seconds(self) -> float | None:
        """Total elapsed runtime in seconds when finished_at is recorded."""
        if self.finished_at is None:
            return None
        elapsed = (_ensure_utc(self.finished_at) - _ensure_utc(self.started_at)).total_seconds()
        return round(elapsed, 2)


class DashboardStats(BaseModel):
    """Aggregated KPI counts for the mini-CRM header."""

    total_posts_seen: int
    qualified_leads: int
    filtered_out_posts: int
    hot_leads: int
    by_crm_status: dict[str, int]
    by_source: dict[str, int]
    last_run: ScrapeRunRead | None = None


class HealthResponse(BaseModel):
    """Service readiness and runtime configuration summary."""

    status: str
    database: str
    scheduler_running: bool
    llm_provider: str
    auth_required: bool
    enabled_collectors: list[str]
    active_notifiers: list[str]
