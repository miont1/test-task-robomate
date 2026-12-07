"""FastAPI dependency injection helpers for database sessions and services."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.lead_service import LeadService
from app.services.pipeline import PipelineService
from app.services.scheduler import SchedulerManager


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an async SQLAlchemy session scoped to the incoming HTTP request."""
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        yield session


def get_pipeline_service(request: Request) -> PipelineService:
    """Return the singleton PipelineService attached to app state."""
    return request.app.state.pipeline


def get_lead_service(request: Request) -> LeadService:
    """Return the LeadService attached to app state."""
    return request.app.state.lead_service


def get_scheduler(request: Request) -> SchedulerManager | None:
    """Return the active SchedulerManager when scheduling is enabled."""
    return getattr(request.app.state, "scheduler", None)
