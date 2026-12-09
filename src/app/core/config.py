"""Application configuration and Robomate company profile loader."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class CompanyProfile(BaseModel):
    """Structured Robomate positioning, scoring rubric, and outreach rules."""

    company_name: str
    tagline: str
    core_services: list[str]
    ideal_client_profile: list[str]
    scoring_rubric: dict[str, str]
    pitch_guidelines: list[str]


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "Robomate LeadGen"
    app_env: str = "development"
    log_level: str = "INFO"
    company_profile_path: str = "config/company_profile.yaml"
    api_key: SecretStr | None = None

    # Database
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/robomate_leadgen"

    # Pipeline & Scheduler
    scrape_interval_minutes: int = Field(default=30, ge=1)
    run_scrape_on_startup: bool = False
    freshness_hours: int = Field(default=168, ge=1)
    hn_freelancer_freshness_hours: int = Field(default=336, ge=1)
    # Caps the number of posts sent to the LLM after DB deduplication and PreFilter.
    max_posts_per_run: int = Field(default=25, ge=1, le=500)
    hot_lead_score_threshold: int = Field(default=7, ge=1, le=10)

    # Ingestion Sources
    enabled_collectors: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["hackernews", "remoteok"]
    )
    hn_queries: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "AI agent",
            "LLM automation",
            "workflow automation",
            "RAG",
            "n8n",
        ]
    )
    hn_hits_per_query: int = Field(default=25, ge=1, le=100)
    hn_include_hiring_threads: bool = True

    remoteok_api_url: str = "https://remoteok.com/api"
    remoteok_user_agent: str = "RobomateLeadGen/0.1 (B2B AI automation monitor)"
    remoteok_max_jobs: int = Field(default=100, ge=1, le=500)

    # LLM Provider
    llm_provider: Literal["openai", "mock"] = "openai"
    llm_concurrency: int = Field(default=5, ge=1, le=50)
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_timeout_seconds: float = Field(default=45.0, gt=0)

    # Telegram Notifier
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    # Airtable Notifier
    airtable_api_key: SecretStr | None = None
    airtable_base_id: str | None = None
    airtable_table_name: str = "Leads"
    airtable_base_rps: float = Field(default=5.0, gt=0)
    airtable_pat_rps: float = Field(default=50.0, gt=0)

    # Shared HTTP settings
    http_timeout_seconds: float = Field(default=20.0, gt=0)

    @field_validator("enabled_collectors", "hn_queries", mode="before")
    @classmethod
    def _parse_csv_or_list(cls, value: Any) -> list[str]:
        """Parse comma-separated strings or JSON/Python lists into clean string lists."""
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("[") and raw.endswith("]"):
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            return [part.strip() for part in raw.split(",") if part.strip()]
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if str(item).strip()]
        return []

    @field_validator(
        "api_key",
        "openai_api_key",
        "openai_base_url",
        "telegram_bot_token",
        "telegram_chat_id",
        "airtable_api_key",
        "airtable_base_id",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: Any) -> Any:
        """Normalize empty or whitespace-only optional secrets to None."""
        if isinstance(value, SecretStr):
            stripped = value.get_secret_value().strip()
            return SecretStr(stripped) if stripped else None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="after")
    def _require_api_key_in_production(self) -> Settings:
        """Fail closed if production mode is started without API_KEY configured."""
        if self.app_env.strip().lower() in {"production", "prod"} and self.api_key is None:
            raise ValueError("API_KEY must be set when APP_ENV is 'production'.")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


def load_company_profile(path: str | Path) -> CompanyProfile:
    """Load and validate the Robomate profile YAML file."""
    resolved = Path(path)
    if not resolved.is_absolute() and not resolved.exists():
        repo_root = Path(__file__).resolve().parents[3]
        candidate = repo_root / resolved
        if candidate.exists():
            resolved = candidate

    with resolved.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return CompanyProfile.model_validate(data)
