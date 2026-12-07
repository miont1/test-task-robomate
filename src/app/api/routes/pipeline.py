"""Pipeline execution trigger and run history endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_lead_service, get_pipeline_service
from app.core.security import require_api_key
from app.db.models import RunTrigger
from app.schemas.run import ScrapeRunRead
from app.services.lead_service import LeadService
from app.services.pipeline import PipelineService

router = APIRouter(tags=["pipeline"])


@router.post(
    "/pipeline/run",
    response_model=ScrapeRunRead,
    dependencies=[Depends(require_api_key)],
)
async def trigger_pipeline_run(
    pipeline: PipelineService = Depends(get_pipeline_service),
) -> ScrapeRunRead:
    """Execute one manual end-to-end scrape, filter, qualification, and alert run."""
    return await pipeline.run(trigger=RunTrigger.MANUAL)


@router.get("/runs", response_model=list[ScrapeRunRead])
async def list_pipeline_runs(
    limit: int = Query(default=20, ge=1, le=100),
    lead_service: LeadService = Depends(get_lead_service),
) -> list[ScrapeRunRead]:
    """List recent scrape runs ordered newest-first."""
    return await lead_service.list_runs(limit=limit)
