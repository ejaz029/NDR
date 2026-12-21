"""Resilient client package for the Dellivery TMS sandbox API."""

from app.tms.client import TmsClient
from app.tms.exceptions import (
    TmsAmbiguousWriteError,
    TmsAuthError,
    TmsError,
    TmsInvalidResponseError,
    TmsNotFoundError,
    TmsRateLimitError,
    TmsServerError,
    TmsValidationError,
)
from app.tms.idempotency import build_idempotency_key, hash_api_key
from app.tms.rate_limiter import PerKeyRateLimiter
from app.tms.validators import (
    IST,
    VALID_SLOTS,
    validate_pincode_format,
    validate_reattempt_date,
    validate_slot,
)

__all__ = [
    "IST",
    "VALID_SLOTS",
    "PerKeyRateLimiter",
    "TmsAmbiguousWriteError",
    "TmsAuthError",
    "TmsClient",
    "TmsError",
    "TmsInvalidResponseError",
    "TmsNotFoundError",
    "TmsRateLimitError",
    "TmsServerError",
    "TmsValidationError",
    "build_idempotency_key",
    "hash_api_key",
    "validate_pincode_format",
    "validate_reattempt_date",
    "validate_slot",
]
