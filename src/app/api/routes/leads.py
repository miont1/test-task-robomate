"""Mini-CRM endpoints for viewing, filtering, and updating leads and stats."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session, get_lead_service
from app.core.security import get_runtime_settings, require_api_key
from app.db.models import CRMStatus
from app.schemas.lead import LeadListResponse, LeadRead, LeadStatusUpdate
from app.schemas.run import DashboardStats
from app.services.lead_service import LeadService

router = APIRouter(tags=["leads"])


@router.get("/leads", response_model=LeadListResponse)
async def list_leads(
    qualified_only: bool = Query(default=True),
    min_score: int | None = Query(default=None, ge=1, le=10),
    crm_status: CRMStatus | None = Query(default=None),
    source: str | None = Query(default=None),
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
    lead_service: LeadService = Depends(get_lead_service),
) -> LeadListResponse:
    """List leads with CRM filters, defaulting to qualified leads only."""
    items, total = await lead_service.list_leads(
        session,
        qualified_only=qualified_only,
        min_score=min_score,
        crm_status=crm_status,
        source=source,
        search=search,
        limit=limit,
        offset=offset,
    )
    return LeadListResponse(
        items=[LeadRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/leads/{lead_id}", response_model=LeadRead)
async def get_lead(
    lead_id: int,
    session: AsyncSession = Depends(get_db_session),
    lead_service: LeadService = Depends(get_lead_service),
) -> LeadRead:
    """Retrieve a single lead by ID along with its notification delivery logs."""
    lead = await lead_service.get_lead(session, lead_id)
    if lead is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Lead {lead_id} not found.",
        )
    return LeadRead.model_validate(lead)


@router.patch(
    "/leads/{lead_id}/status",
    response_model=LeadRead,
    dependencies=[Depends(require_api_key)],
)
async def update_lead_status(
    lead_id: int,
    payload: LeadStatusUpdate,
    session: AsyncSession = Depends(get_db_session),
    lead_service: LeadService = Depends(get_lead_service),
) -> LeadRead:
    """Update a lead's CRM status ('new', 'contacted', or 'rejected')."""
    updated = await lead_service.update_crm_status(session, lead_id, payload.crm_status)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Lead {lead_id} not found.",
        )
    return LeadRead.model_validate(updated)


@router.get("/stats", response_model=DashboardStats)
async def get_dashboard_stats(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    lead_service: LeadService = Depends(get_lead_service),
) -> DashboardStats:
    """Return KPI counts by status/source and the most recent scrape run."""
    settings = get_runtime_settings(request)
    return await lead_service.get_dashboard_stats(
        session,
        hot_threshold=settings.hot_lead_score_threshold,
    )
