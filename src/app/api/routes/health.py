"""Health and readiness check endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.deps import get_lead_service, get_scheduler
from app.core.exceptions import DatabaseUnavailableError
from app.core.security import get_runtime_settings
from app.schemas.run import HealthResponse
from app.services.lead_service import LeadService
from app.services.scheduler import SchedulerManager

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check(
    request: Request,
    lead_service: LeadService = Depends(get_lead_service),
    scheduler: SchedulerManager | None = Depends(get_scheduler),
) -> HealthResponse:
    """Report database connectivity, scheduler status, and active integrations."""
    settings = get_runtime_settings(request)
    db_status = "ok"
    try:
        await lead_service.check_database_health()
    except DatabaseUnavailableError:
        db_status = "error"

    collectors = getattr(request.app.state, "collectors", [])
    notifiers = getattr(request.app.state, "notifiers", [])

    return HealthResponse(
        status="ok" if db_status == "ok" else "degraded",
        database=db_status,
        scheduler_running=bool(scheduler and scheduler.is_running),
        llm_provider=settings.llm_provider,
        auth_required=bool(settings.api_key),
        enabled_collectors=[c.source_name for c in collectors],
        active_notifiers=[n.channel_name for n in notifiers],
    )
