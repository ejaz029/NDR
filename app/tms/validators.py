"""Deterministic validators for TMS dates, slots, and pincodes."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.tms.exceptions import TmsValidationError

IST = ZoneInfo("Asia/Kolkata")
VALID_SLOTS: frozenset[str] = frozenset({"morning", "afternoon", "evening"})
_PINCODE_RE = re.compile(r"^\d{6}$")


def today_ist(now: datetime | None = None) -> date:
    """Return today's calendar date in IST (Asia/Kolkata)."""
    if now is None:
        return datetime.now(IST).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=IST).date()
    return now.astimezone(IST).date()


def validate_reattempt_date(
    target_date: date | str,
    *,
    now: datetime | None = None,
) -> date:
    """Validate that a re-attempt date is today..today+3 in IST and not Sunday.

    Raises:
        TmsValidationError: If parsing fails, the date falls outside the IST
            window, or the date is a Sunday.
    """
    if isinstance(target_date, str):
        try:
            parsed = date.fromisoformat(target_date.strip())
        except ValueError as exc:
            raise TmsValidationError(
                f"Invalid date format '{target_date}'. Expected YYYY-MM-DD.",
                error_code="BAD_DATE_FORMAT",
            ) from exc
    else:
        parsed = target_date

    start = today_ist(now)
    end = start + timedelta(days=3)
    if parsed < start or parsed > end:
        raise TmsValidationError(
            f"Re-attempt date must be between {start.isoformat()} and {end.isoformat()} (IST).",
            error_code="BAD_DATE",
        )
    if parsed.weekday() == 6:
        raise TmsValidationError(
            f"Re-attempt date {parsed.isoformat()} is a Sunday; deliveries are not scheduled "
            "on Sundays.",
            error_code="SUNDAY_NOT_ALLOWED",
        )
    return parsed


def validate_slot(slot: str) -> str:
    """Validate and normalize a delivery slot."""
    normalized = slot.strip().lower()
    if normalized not in VALID_SLOTS:
        allowed = ", ".join(sorted(VALID_SLOTS))
        raise TmsValidationError(
            f"Invalid delivery slot '{slot}'. Expected one of: {allowed}.",
            error_code="BAD_SLOT",
        )
    return normalized


def validate_pincode_format(pincode: str) -> str:
    """Validate that a pincode is exactly 6 ASCII digits.

    Note: matches live TMS format check (e.g. ``40002`` -> ``valid: false``,
    ``999999`` -> ``valid: true, serviceable: false``).
    """
    cleaned = pincode.strip()
    if not _PINCODE_RE.match(cleaned):
        raise TmsValidationError(
            f"Invalid pincode format '{cleaned}'. Must be exactly 6 digits.",
            error_code="BAD_PINCODE_FORMAT",
        )
    return cleaned
