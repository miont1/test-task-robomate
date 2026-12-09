"""Mini-CRM endpoints for viewing, filtering, and updating leads and stats."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import get_lead_service
from app.core.security import get_runtime_settings, require_api_key
from app.db.models import CRMStatus
from app.schemas.lead import LeadListResponse, LeadRead, LeadStatusUpdate
from app.schemas.run import DashboardStats
from app.services.lead_service import LeadService

router = APIRouter(tags=["leads"], dependencies=[Depends(require_api_key)])


@router.get("/leads", response_model=LeadListResponse)
async def list_leads(
    qualified_only: bool = Query(default=True),
    min_score: int | None = Query(default=None, ge=1, le=10),
    crm_status: CRMStatus | None = Query(default=None),
    source: str | None = Query(default=None, max_length=50),
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    lead_service: LeadService = Depends(get_lead_service),
) -> LeadListResponse:
    """List leads with CRM filters, defaulting to qualified leads only."""
    return await lead_service.list_leads(
        qualified_only=qualified_only,
        min_score=min_score,
        crm_status=crm_status,
        source=source,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/leads/{lead_id}", response_model=LeadRead)
async def get_lead(
    lead_id: int,
    lead_service: LeadService = Depends(get_lead_service),
) -> LeadRead:
    """Retrieve a single lead by ID along with its notification delivery logs."""
    return await lead_service.get_lead(lead_id)


@router.patch(
    "/leads/{lead_id}/status",
    response_model=LeadRead,
)
async def update_lead_status(
    lead_id: int,
    payload: LeadStatusUpdate,
    lead_service: LeadService = Depends(get_lead_service),
) -> LeadRead:
    """Update a lead's CRM status ('new', 'contacted', or 'rejected')."""
    return await lead_service.update_crm_status(lead_id, payload.crm_status)


@router.get("/stats", response_model=DashboardStats)
async def get_dashboard_stats(
    request: Request,
    lead_service: LeadService = Depends(get_lead_service),
) -> DashboardStats:
    """Return KPI counts by status/source and the most recent scrape run."""
    settings = get_runtime_settings(request)
    return await lead_service.get_dashboard_stats(
        hot_threshold=settings.hot_lead_score_threshold,
    )
