"""Pydantic v2 schemas for LLM qualification output and CRM lead endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    pitch_draft: str | None = Field(
        default=None,
        max_length=2000,
        description=(
            "Personalized 3-4 sentence B2B outreach message tailored for Robomate when score >= 6. "
            "MUST be null when score < 6."
        ),
    )
    qualification_reasoning: str = Field(
        ...,
        min_length=5,
        max_length=1000,
        description="Brief explanation justifying the assigned score against Robomate's rubric.",
    )

    @model_validator(mode="after")
    def _normalize_pitch_for_score(self) -> LeadQualification:
        """Drop or normalize pitch_draft when score < 6 to eliminate low-fit outreach noise."""
        if self.score < 6:
            self.pitch_draft = None
        elif self.pitch_draft is not None:
            stripped = self.pitch_draft.strip()
            self.pitch_draft = stripped or None
        return self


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


class HotLeadPayload(BaseModel):
    """Persistence-agnostic hot-lead payload passed to external notifiers."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    source_channel: str | None = None
    external_id: str
    url: str
    author: str | None = None
    title: str
    published_at: datetime
    score: int | None = None
    pain_summary: str | None = None
    budget_stage_estimate: str | None = None
    pitch_draft: str | None = None
    crm_status: CRMStatus


class NotificationResult(BaseModel):
    """Outcome of delivering a hot lead to a single external channel."""

    channel: str
    success: bool
    external_record_id: str | None = None
    error_message: str | None = None


class NotificationTestRequest(BaseModel):
    """Optional request payload for triggering a manual test notification."""

    lead_id: int | None = Field(default=None, ge=1)
    channel: str | None = Field(default=None, max_length=50)


class NotificationTestResponse(BaseModel):
    """Summary of a manual test notification dispatch."""

    lead_id: int
    is_synthetic: bool
    results: list[NotificationResult]
