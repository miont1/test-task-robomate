"""FastAPI dependency injection helpers for application services."""

from __future__ import annotations

from fastapi import Request

from app.services.lead_service import LeadService
from app.services.pipeline import PipelineService
from app.services.scheduler import SchedulerManager


def get_pipeline_service(request: Request) -> PipelineService:
    """Return the singleton PipelineService attached to app state."""
    return request.app.state.pipeline


def get_lead_service(request: Request) -> LeadService:
    """Return the LeadService attached to app state."""
    return request.app.state.lead_service


def get_scheduler(request: Request) -> SchedulerManager | None:
    """Return the active SchedulerManager when scheduling is enabled."""
    return getattr(request.app.state, "scheduler", None)
