"""Pydantic v2 schemas for LLM qualification output and CRM lead endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import CRMStatus, NotificationStatus, ProcessingStatus


class LeadQualification(BaseModel):
    """Strict Structured Output schema returned by the LLM qualifier."""

    score: int = Field(
        ...,
        ge=1,
        le=10,
        description=(
            "B2B relevance and conversion likelihood score from 1 (low) to 10 (urgent fit)."
        ),
    )
    pain_summary: str = Field(
        ...,
        min_length=5,
        max_length=1000,
        description="Concise summary of the prospect's pain point, bottleneck, or technical goal.",
    )
    budget_stage_estimate: str = Field(
        ...,
        min_length=2,
        max_length=255,
        description=(
            "Estimated budget signal, company stage, or engagement model "
            "(e.g. Seed SaaS, $5k+ project, outstaffing retainer)."
        ),
    )
    pitch_draft: str = Field(
        ...,
        min_length=10,
        max_length=2000,
        description="Personalized 3-4 sentence B2B outreach message tailored for Robomate.",
    )
    qualification_reasoning: str = Field(
        ...,
        min_length=5,
        max_length=1000,
        description="Brief explanation justifying the assigned score against Robomate's rubric.",
    )


class NotificationLogRead(BaseModel):
    """Serialized hot-lead notification attempt."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    channel: str
    status: NotificationStatus
    external_record_id: str | None = None
    error_message: str | None = None
    sent_at: datetime


class LeadRead(BaseModel):
    """Serialized lead record exposed by CRM endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    source_channel: str | None = None
    external_id: str
    url: str
    author: str | None = None
    title: str
    body: str
    published_at: datetime
    fetched_at: datetime
    processing_status: ProcessingStatus
    filter_reason: str | None = None
    score: int | None = None
    pain_summary: str | None = None
    budget_stage_estimate: str | None = None
    pitch_draft: str | None = None
    qualification_reasoning: str | None = None
    llm_model: str | None = None
    crm_status: CRMStatus
    raw_metadata: dict[str, Any] | None = None
    scrape_run_id: int | None = None
    created_at: datetime
    updated_at: datetime
    notifications: list[NotificationLogRead] = Field(default_factory=list)


class LeadListResponse(BaseModel):
    """Paginated list of leads returned by GET /api/leads."""

    items: list[LeadRead]
    total: int
    limit: int
    offset: int


class LeadStatusUpdate(BaseModel):
    """Request payload for updating a lead's CRM workflow status."""

    crm_status: CRMStatus
