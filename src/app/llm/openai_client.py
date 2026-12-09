"""OpenAI Structured Outputs qualifier with transient error retries."""

from __future__ import annotations

import openai
from openai import AsyncOpenAI
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.collectors.base import RawPost
from app.core.config import CompanyProfile, Settings
from app.core.logging import get_logger
from app.llm.base import BaseLLMQualifier, build_system_prompt, build_user_prompt
from app.schemas.lead import LeadQualification

logger = get_logger(__name__)

_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

_RETRYABLE_OPENAI_ERRORS = (
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.RateLimitError,
    openai.InternalServerError,
)


class OpenAIQualifier(BaseLLMQualifier):
    """Qualify leads and draft pitches via OpenAI Structured Outputs (Pydantic v2)."""

    def __init__(
        self,
        *,
        api_key: str,
        profile: CompanyProfile,
        model: str = "gpt-4o-mini",
        base_url: str | None = None,
        temperature: float = 0.0,
        timeout_seconds: float = 45.0,
        max_attempts: int = 3,
        retry_min_wait: float = 1.0,
        retry_max_wait: float = 10.0,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.model_name = model
        self._temperature = temperature
        self._system_prompt = build_system_prompt(profile)
        self._max_attempts = max_attempts
        self._retry_min_wait = retry_min_wait
        self._retry_max_wait = retry_max_wait
        self._owns_client = client is None
        resolved_base_url = (
            base_url.strip() if base_url and base_url.strip() else _DEFAULT_OPENAI_BASE_URL
        )
        self._client = client or AsyncOpenAI(
            api_key=api_key,
            base_url=resolved_base_url,
            timeout=timeout_seconds,
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        profile: CompanyProfile,
    ) -> OpenAIQualifier:
        """Instantiate OpenAIQualifier from runtime settings."""
        if not settings.openai_api_key:
            raise ValueError(
                "OPENAI_API_KEY is required when LLM_PROVIDER='openai'. "
                "Set OPENAI_API_KEY or switch to LLM_PROVIDER='mock' for offline demos."
            )
        return cls(
            api_key=settings.openai_api_key.get_secret_value(),
            profile=profile,
            model=settings.openai_model,
            base_url=settings.openai_base_url,
            timeout_seconds=settings.openai_timeout_seconds,
        )

    async def qualify(self, post: RawPost) -> LeadQualification:
        """Invoke OpenAI structured chat completions with retries and return LeadQualification."""
        user_prompt = build_user_prompt(post)
        parse_fn = (
            getattr(self._client.chat.completions, "parse", None)
            or self._client.beta.chat.completions.parse
        )

        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(
                multiplier=1,
                min=self._retry_min_wait,
                max=self._retry_max_wait,
            ),
            retry=retry_if_exception_type(_RETRYABLE_OPENAI_ERRORS),
            reraise=True,
        ):
            with attempt:
                completion = await parse_fn(
                    model=self.model_name,
                    temperature=self._temperature,
                    messages=[
                        {"role": "system", "content": self._system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    response_format=LeadQualification,
                )
                message = completion.choices[0].message
                parsed = getattr(message, "parsed", None)
                if not isinstance(parsed, LeadQualification):
                    refusal = getattr(message, "refusal", None)
                    raise ValueError(
                        "OpenAI did not return a valid LeadQualification payload "
                        f"(refusal={refusal})."
                    )
                return parsed

        raise RuntimeError("Unreachable retry loop termination in OpenAIQualifier.")

    async def close(self) -> None:
        """Close the internally managed AsyncOpenAI HTTP client."""
        if self._owns_client:
            await self._client.close()
