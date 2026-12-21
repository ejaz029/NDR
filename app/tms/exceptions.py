"""Typed exception hierarchy for TMS API operations."""

from __future__ import annotations


class TmsError(Exception):
    """Base exception for all TMS client errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.retry_after = retry_after

    def __str__(self) -> str:
        prefix = f"[{self.status_code}] " if self.status_code is not None else ""
        code = f"{self.error_code}: " if self.error_code else ""
        return f"{prefix}{code}{self.message}"


class TmsAuthError(TmsError):
    """Raised on missing/invalid API credentials (HTTP 401/403)."""


class TmsNotFoundError(TmsError):
    """Raised when a shipment or resource is not found (HTTP 404)."""


class TmsValidationError(TmsError):
    """Raised on pre-flight or server-side validation failures (HTTP 400/422)."""


class TmsRateLimitError(TmsError):
    """Raised when HTTP 429 retries are exhausted."""


class TmsServerError(TmsError):
    """Raised when HTTP 5xx or transport retries are exhausted on a read."""


class TmsAmbiguousWriteError(TmsError):
    """Raised when a write may have succeeded but outcome could not be confirmed."""


class TmsInvalidResponseError(TmsError):
    """Raised when TMS returns invalid JSON or an unexpected schema."""
