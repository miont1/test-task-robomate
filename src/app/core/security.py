"""Optional API-key authentication for mutating endpoints."""

from __future__ import annotations

import secrets

from fastapi import HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader

from app.core.config import Settings, get_settings

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def get_runtime_settings(request: Request) -> Settings:
    """Read settings attached to FastAPI app state, falling back to global settings."""
    app_settings = getattr(request.app.state, "settings", None)
    if isinstance(app_settings, Settings):
        return app_settings
    return get_settings()


async def require_api_key(
    request: Request,
    provided_key: str | None = Security(_api_key_header),
) -> None:
    """Validate X-API-Key when API_KEY is configured; fail closed in production."""
    settings = get_runtime_settings(request)
    expected_key = settings.api_key.get_secret_value() if settings.api_key else None
    if not expected_key:
        if settings.app_env.strip().lower() in {"production", "prod"}:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="API_KEY is required in production mode.",
            )
        return

    if not provided_key or not secrets.compare_digest(
        provided_key.encode("utf-8"),
        expected_key.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key header.",
        )
