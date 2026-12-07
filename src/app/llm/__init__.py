"""LLM qualification factory and exports."""

from __future__ import annotations

from app.core.config import CompanyProfile, Settings
from app.llm.base import BaseLLMQualifier, build_system_prompt, build_user_prompt
from app.llm.mock_client import MockLLMQualifier
from app.llm.openai_client import OpenAIQualifier


def build_llm_qualifier(
    settings: Settings,
    *,
    profile: CompanyProfile,
) -> BaseLLMQualifier:
    """Instantiate the configured LLM qualifier ('openai' or 'mock')."""
    if settings.llm_provider == "mock":
        return MockLLMQualifier(profile=profile)
    if settings.llm_provider == "openai":
        return OpenAIQualifier.from_settings(settings, profile=profile)
    raise ValueError(f"Unsupported LLM provider: {settings.llm_provider}")


__all__ = [
    "BaseLLMQualifier",
    "MockLLMQualifier",
    "OpenAIQualifier",
    "build_llm_qualifier",
    "build_system_prompt",
    "build_user_prompt",
]
