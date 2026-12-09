"""Pipeline execution trigger, test notification, and run history endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query

from app.api.deps import get_lead_service, get_pipeline_service
from app.core.security import require_api_key
from app.db.models import RunTrigger
from app.schemas.lead import (
    HotLeadPayload,
    NotificationTestRequest,
    NotificationTestResponse,
)
from app.schemas.run import ScrapeRunRead
from app.services.lead_service import LeadService
from app.services.pipeline import PipelineService

router = APIRouter(tags=["pipeline"], dependencies=[Depends(require_api_key)])


@router.post(
    "/pipeline/run",
    response_model=ScrapeRunRead,
)
async def trigger_pipeline_run(
    pipeline: PipelineService = Depends(get_pipeline_service),
) -> ScrapeRunRead:
    """Execute one manual end-to-end scrape, filter, qualification, and alert run."""
    return await pipeline.run(trigger=RunTrigger.MANUAL)


@router.post(
    "/notifications/test",
    response_model=NotificationTestResponse,
)
async def send_test_notification(
    payload: NotificationTestRequest | None = Body(default=None),
    pipeline: PipelineService = Depends(get_pipeline_service),
    lead_service: LeadService = Depends(get_lead_service),
) -> NotificationTestResponse:
    """Send a test alert to active channels using an existing lead or synthetic payload."""
    target_lead: HotLeadPayload | None = None
    channel: str | None = None

    if payload is not None:
        channel = payload.channel
        if payload.lead_id is not None:
            lead = await lead_service.get_lead(payload.lead_id)
            target_lead = HotLeadPayload.model_validate(lead)

    sent_lead, is_synthetic, results = await pipeline.send_test_notification(
        lead=target_lead,
        channel=channel,
    )
    return NotificationTestResponse(
        lead_id=sent_lead.id,
        is_synthetic=is_synthetic,
        results=results,
    )


@router.get("/runs", response_model=list[ScrapeRunRead])
async def list_pipeline_runs(
    limit: int = Query(default=20, ge=1, le=100),
    lead_service: LeadService = Depends(get_lead_service),
) -> list[ScrapeRunRead]:
    """List recent scrape runs ordered newest-first."""
    return await lead_service.list_runs(limit=limit)
