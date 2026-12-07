"""Deterministic zero-token LLM qualifier for tests and offline demos."""

from __future__ import annotations

import re

from app.collectors.base import RawPost
from app.core.config import CompanyProfile
from app.llm.base import BaseLLMQualifier
from app.schemas.lead import LeadQualification

_STRONG_AI_RE = re.compile(
    r"\b(?:ai\s+agents?|agentic|llms?|rag|langchain|langgraph|openai|anthropic|claude|mcp)\b",
    re.IGNORECASE,
)
_AUTOMATION_RE = re.compile(
    r"\b(?:automation|automat(?:e|ed|ing)|workflows?|n8n|make\.com|zapier|scraping|scrapers?|fastapi)\b",
    re.IGNORECASE,
)
_URGENCY_RE = re.compile(
    r"\b(?:seeking\s+freelancer|agency|contractor|budget|retainer|paid\s+project|urgent|asap)\b",
    re.IGNORECASE,
)


class MockLLMQualifier(BaseLLMQualifier):
    """Rule-assisted mock qualifier producing realistic Structured Outputs without API calls."""

    def __init__(self, *, profile: CompanyProfile) -> None:
        self.model_name = "mock-robomate-v1"
        self._profile = profile

    async def qualify(self, post: RawPost) -> LeadQualification:
        """Score a post deterministically and draft a pitch only when score >= 6."""
        text = post.full_text
        has_strong_ai = bool(_STRONG_AI_RE.search(text))
        has_automation = bool(_AUTOMATION_RE.search(text))
        has_urgency = bool(_URGENCY_RE.search(text))
        is_job_board = (
            post.source == "remoteok" or "who is hiring" in (post.source_channel or "").lower()
        )

        if has_strong_ai and has_automation and has_urgency and not is_job_board:
            score = 9
        elif (has_strong_ai or has_automation) and has_urgency and not is_job_board:
            score = 8
        elif has_strong_ai and has_automation and is_job_board:
            score = 7
        elif (has_strong_ai or has_automation) and is_job_board:
            score = 6
        elif has_strong_ai or has_automation:
            score = 5
        else:
            score = 3

        meta = post.raw_metadata or {}
        salary_min = meta.get("salary_min")
        salary_max = meta.get("salary_max")
        if salary_min or salary_max:
            budget_stage = (
                f"Funded role (${salary_min or '?'} - ${salary_max or '?'}/yr equivalent; "
                "strong B2B outstaffing/retainer budget)"
            )
        elif has_urgency:
            budget_stage = "Active contractor/agency budget indicated"
        elif is_job_board:
            budget_stage = "Approved hiring headcount (candidate for B2B outstaffing retainer)"
        else:
            budget_stage = "Early scoping / exploratory B2B stage"

        company_or_author = post.author or "your team"
        pitch_draft: str | None = None

        if is_job_board:
            role_label = str(meta.get("position") or post.title).strip()
            pain_summary = (
                f"{company_or_author} is hiring for '{role_label}' to build and scale "
                "AI/automation capabilities, indicating immediate engineering capacity demand."
            )
            if score >= 6:
                pitch_draft = (
                    f"Hi {company_or_author} team — saw your opening for {role_label}. "
                    f"At {self._profile.company_name}, we help teams skip 2-3 months of "
                    "recruiting by plugging in a dedicated AI & Python automation squad on a "
                    "flexible B2B outstaff or turnkey delivery model. Happy to share how we've "
                    "shipped similar LLM and workflow pipelines on a 15-minute intro call?"
                )
        else:
            pain_summary = (
                f"Prospect ({company_or_author}) seeks help building or automating AI/LLM "
                f"workflows around '{post.title[:90]}'."
            )
            if score >= 6:
                pitch_draft = (
                    f"Hi {company_or_author} — noticed your post regarding '{post.title[:80]}'. "
                    f"At {self._profile.company_name}, we specialize in production AI agents, RAG "
                    "systems, and Python/n8n workflow automation with fast iterative delivery. "
                    "Would you be open to a quick 15-minute scoping call to map out a concrete "
                    "architecture and timeline?"
                )

        reasoning = (
            f"Assigned {score}/10 (strong_ai={has_strong_ai}, automation={has_automation}, "
            f"urgency={has_urgency}, job_board={is_job_board})."
        )

        return LeadQualification(
            score=score,
            pain_summary=pain_summary,
            budget_stage_estimate=budget_stage[:255],
            pitch_draft=pitch_draft,
            qualification_reasoning=reasoning,
        )
