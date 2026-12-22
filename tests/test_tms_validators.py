"""Unit tests for deterministic TMS date, slot, and pincode validators."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from app.tms.exceptions import TmsValidationError
from app.tms.validators import (
    today_ist,
    validate_pincode_format,
    validate_reattempt_date,
    validate_slot,
)


def test_today_ist_respects_utc_midnight_boundary() -> None:
    # 2026-12-21 19:00 UTC == 2026-12-22 00:30 IST
    utc_now = datetime(2026, 12, 21, 19, 0, tzinfo=UTC)
    assert today_ist(utc_now) == date(2026, 12, 22)


def test_validate_reattempt_date_allows_today_through_plus_3_non_sunday() -> None:
    # 2026-12-21 is Monday IST -> window is Mon..Thu (21..24)
    monday = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
    assert validate_reattempt_date("2026-12-21", now=monday) == date(2026, 12, 21)
    assert validate_reattempt_date("2026-12-24", now=monday) == date(2026, 12, 24)


def test_validate_reattempt_date_rejects_past_and_beyond_window() -> None:
    monday = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
    with pytest.raises(TmsValidationError) as past_exc:
        validate_reattempt_date("2026-12-20", now=monday)
    assert past_exc.value.error_code == "BAD_DATE"

    with pytest.raises(TmsValidationError) as future_exc:
        validate_reattempt_date("2026-12-25", now=monday)
    assert future_exc.value.error_code == "BAD_DATE"


def test_validate_reattempt_date_rejects_sunday() -> None:
    # 2026-12-26 is Saturday; 2026-12-27 is Sunday
    saturday = datetime(2026, 12, 26, 6, 0, tzinfo=UTC)
    with pytest.raises(TmsValidationError) as exc:
        validate_reattempt_date("2026-12-27", now=saturday)
    assert exc.value.error_code == "SUNDAY_NOT_ALLOWED"
    # Monday Dec 28 is +2 from Saturday Dec 26 and is valid
    assert validate_reattempt_date("2026-12-28", now=saturday) == date(2026, 12, 28)


def test_validate_reattempt_date_rejects_bad_format() -> None:
    with pytest.raises(TmsValidationError) as exc:
        validate_reattempt_date("21-12-2026")
    assert exc.value.error_code == "BAD_DATE_FORMAT"


@pytest.mark.parametrize(
    "raw,expected", [("morning", "morning"), (" Afternoon ", "afternoon"), ("EVENING", "evening")]
)
def test_validate_slot_valid(raw: str, expected: str) -> None:
    assert validate_slot(raw) == expected


def test_validate_slot_invalid() -> None:
    with pytest.raises(TmsValidationError) as exc:
        validate_slot("midnight")
    assert exc.value.error_code == "BAD_SLOT"


@pytest.mark.parametrize("pin", ["400021", "110016", " 560038 "])
def test_validate_pincode_format_valid(pin: str) -> None:
    assert len(validate_pincode_format(pin)) == 6


@pytest.mark.parametrize("pin", ["40002", "4000211", "40A021", "", "   "])
def test_validate_pincode_format_invalid(pin: str) -> None:
    with pytest.raises(TmsValidationError) as exc:
        validate_pincode_format(pin)
    assert exc.value.error_code == "BAD_PINCODE_FORMAT"
