"""Base LLM qualifier contract and Robomate prompt builders."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.collectors.base import RawPost
from app.core.config import CompanyProfile
from app.schemas.lead import LeadQualification


class BaseLLMQualifier(ABC):
    """Abstract interface for AI lead qualification and pitch generation."""

    model_name: str

    @abstractmethod
    async def qualify(self, post: RawPost) -> LeadQualification:
        """Analyze a pre-filtered post and return strict structured qualification output."""

    async def close(self) -> None:
        """Release underlying client resources when shutting down."""
        return None


def build_system_prompt(profile: CompanyProfile) -> str:
    """Build the system instruction from Robomate's editable YAML company profile."""
    services = "\n".join(f"- {item}" for item in profile.core_services)
    icp = "\n".join(f"- {item}" for item in profile.ideal_client_profile)
    rubric = "\n".join(f"- {band}: {desc}" for band, desc in profile.scoring_rubric.items())
    guidelines = "\n".join(f"- {rule}" for rule in profile.pitch_guidelines)

    return (
        f"You are a senior B2B AI automation sales engineer evaluating leads for "
        f"{profile.company_name} ({profile.tagline}).\n\n"
        f"Core services offered by {profile.company_name}:\n{services}\n\n"
        f"Ideal client profile:\n{icp}\n\n"
        f"Scoring rubric (1-10):\n{rubric}\n\n"
        f"Outreach pitch guidelines:\n{guidelines}\n\n"
        "Critical framing rules:\n"
        "- Never write the pitch as an individual job seeker applying for a W2/in-house job.\n"
        "- For job-board listings (source='remoteok' or Hacker News 'Who is hiring' threads), "
        "always position Robomate as a B2B outstaffing partner, dedicated AI/Python engineering "
        "squad, or turnkey AI/automation delivery studio that helps them ship immediately without "
        "months of recruiting overhead.\n"
        "- For direct founder/CTO requests, propose a concrete technical first step and a short "
        "scoping call.\n"
        "- Return strictly valid structured fields matching the schema."
    )


def build_user_prompt(post: RawPost, *, max_body_chars: int = 6000) -> str:
    """Format a normalized RawPost and relevant metadata into an LLM evaluation prompt."""
    body = post.body.strip()
    if len(body) > max_body_chars:
        body = f"{body[:max_body_chars].rstrip()}... [truncated]"

    meta = post.raw_metadata or {}
    meta_parts: list[str] = []
    if meta.get("tags"):
        meta_parts.append(f"Tags: {', '.join(str(t) for t in meta['tags'])}")
    if meta.get("location"):
        meta_parts.append(f"Location: {meta['location']}")
    salary_min = meta.get("salary_min")
    salary_max = meta.get("salary_max")
    if salary_min or salary_max:
        meta_parts.append(f"Salary range: {salary_min or '?'} - {salary_max or '?'}")

    meta_block = "\n".join(meta_parts) if meta_parts else "None"

    return (
        f"Source: {post.source}\n"
        f"Channel: {post.source_channel or 'N/A'}\n"
        f"Author / Company: {post.author or 'Unknown'}\n"
        f"Published At (UTC): {post.published_at.isoformat()}\n"
        f"URL: {post.url}\n"
        f"Metadata:\n{meta_block}\n\n"
        f"Title:\n{post.title}\n\n"
        f"Body:\n{body or '(no body provided)'}"
    )
