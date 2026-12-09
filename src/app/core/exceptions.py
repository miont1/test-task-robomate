"""Custom domain exceptions decoupling services from persistence and HTTP layers."""

from __future__ import annotations


class AppError(Exception):
    """Base application domain exception."""


class LeadNotFoundError(AppError):
    """Raised when a requested lead record does not exist."""

    def __init__(self, lead_id: int) -> None:
        self.lead_id = lead_id
        super().__init__(f"Lead {lead_id} not found.")


class PipelineAlreadyRunningError(AppError):
    """Raised when a pipeline run is requested while another run is active."""

    def __init__(self, message: str = "A pipeline run is already in progress.") -> None:
        super().__init__(message)


class DatabaseUnavailableError(AppError):
    """Raised when the database cannot be reached or fails a readiness check."""


class StorageError(AppError):
    """Raised when a persistence operation fails unexpectedly."""


class NotificationChannelUnavailableError(AppError):
    """Raised when a requested or active notification channel is not configured."""
