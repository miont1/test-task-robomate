"""Shared HTTP resiliency, URL validation, and secret-safe error sanitization."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from urllib.parse import urlsplit

import httpx
from tenacity import RetryCallState, wait_exponential

_TELEGRAM_BOT_PATH_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_AIRTABLE_PAT_RE = re.compile(r"\bpat[A-Za-z0-9._-]{8,}\b")
_BEARER_TOKEN_RE = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)


def is_retryable_http_error(exc: BaseException) -> bool:
    """Return True for transient network errors, timeouts, 429, or 5xx responses."""
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        return status_code == 429 or status_code >= 500
    return False


def parse_retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse a numeric Retry-After header value in seconds when present."""
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        delay = float(raw.strip())
    except ValueError:
        return None
    return max(0.0, delay)


def build_retry_wait(
    *,
    min_wait: float,
    max_wait: float,
    max_retry_after_seconds: float | None = None,
) -> Callable[[RetryCallState], float]:
    """Return a tenacity wait callback honoring 429 Retry-After with exponential fallback."""
    exponential_wait = wait_exponential(multiplier=1, min=min_wait, max=max_wait)

    def _wait(retry_state: RetryCallState) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
            retry_after = parse_retry_after_seconds(exc.response)
            if retry_after is not None:
                if max_retry_after_seconds is not None:
                    return min(retry_after, max_retry_after_seconds)
                return retry_after
        return exponential_wait(retry_state)

    return _wait


def validate_http_url(raw_url: str | None) -> str | None:
    """Return stripped URL if it uses http/https with a non-empty host; otherwise None."""
    if not raw_url:
        return None
    stripped = raw_url.strip()
    if not stripped:
        return None
    try:
        parsed = urlsplit(stripped)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return stripped


def redact_secrets(text: str, secrets_to_redact: Sequence[str] = ()) -> str:
    """Mask explicit secret values and common credential token patterns in text."""
    if not text:
        return text

    sanitized = text
    for secret in secrets_to_redact:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")

    sanitized = _TELEGRAM_BOT_PATH_RE.sub("bot[REDACTED]", sanitized)
    sanitized = _OPENAI_KEY_RE.sub("sk-[REDACTED]", sanitized)
    sanitized = _AIRTABLE_PAT_RE.sub("pat[REDACTED]", sanitized)
    sanitized = _BEARER_TOKEN_RE.sub(r"\1[REDACTED]", sanitized)
    return sanitized


def _extract_safe_api_detail(response: httpx.Response) -> str | None:
    """Extract concise non-sensitive error detail from Telegram or Airtable JSON bodies."""
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None

    description = payload.get("description")
    if isinstance(description, str) and description.strip():
        return description.strip()

    error_obj = payload.get("error")
    if isinstance(error_obj, dict):
        err_type = error_obj.get("type")
        err_msg = error_obj.get("message")
        parts = [
            str(part).strip()
            for part in (err_type, err_msg)
            if isinstance(part, str) and part.strip()
        ]
        if parts:
            return ": ".join(parts)
    elif isinstance(error_obj, str) and error_obj.strip():
        return error_obj.strip()

    return None


def sanitize_http_error(
    exc: BaseException,
    *,
    service_name: str,
    secrets_to_redact: Sequence[str] = (),
    max_length: int = 500,
) -> str:
    """Format an HTTP exception without exposing request URLs, query strings, or tokens."""
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        reason = exc.response.reason_phrase or "Error"
        base = f"{service_name} HTTP {status_code} ({reason})"
        detail = _extract_safe_api_detail(exc.response)
        message = f"{base}: {detail}" if detail else base
    elif isinstance(exc, httpx.TimeoutException):
        message = f"{service_name} request timed out ({type(exc).__name__})"
    elif isinstance(exc, httpx.HTTPError):
        message = f"{service_name} HTTP error ({type(exc).__name__})"
    else:
        message = f"{service_name} error ({type(exc).__name__})"

    return redact_secrets(message, secrets_to_redact)[:max_length]


def sanitize_error_message(
    exc: BaseException,
    *,
    secrets_to_redact: Sequence[str] = (),
    max_length: int = 500,
) -> str:
    """Build a concise, secret-redacted error summary for non-HTTP exceptions."""
    if isinstance(exc, httpx.HTTPError):
        return sanitize_http_error(
            exc,
            service_name="HTTP",
            secrets_to_redact=secrets_to_redact,
            max_length=max_length,
        )

    raw = f"{exc} ({exc.__cause__})" if exc.__cause__ else str(exc)
    if not raw.strip():
        raw = type(exc).__name__
    return redact_secrets(raw, secrets_to_redact)[:max_length]
