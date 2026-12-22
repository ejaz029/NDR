"""Reason-specific dialogue handlers producing pure, testable turn decisions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.agent import parser, templates
from app.tms.exceptions import TmsValidationError
from app.tms.validators import (
    today_ist,
    validate_pincode_format,
    validate_reattempt_date,
    validate_slot,
)

PincodeChecker = Callable[[str], tuple[bool, bool]]  # (valid, serviceable)


@dataclass(slots=True)
class PendingAction:
    """Validated action awaiting explicit customer confirmation before TMS write."""

    action_type: str  # reattempt | address | payment_mode | rto
    payload: dict[str, Any]
    summary: str


@dataclass(slots=True)
class TurnDecision:
    """Pure output from a dialogue handler."""

    reply_text: str
    next_stage: str
    collected: dict[str, Any] = field(default_factory=dict)
    pending_action: PendingAction | None = None
    confirmation_status: str = "none"
    intent: str = "detail"
    event_type: str | None = None
    event_summary: str | None = None


def handle_reattempt_turn(
    *,
    text: str,
    language: str,
    collected: dict[str, Any],
    now: datetime | None = None,
) -> TurnDecision:
    """Collect and validate delivery date + slot (used by NOT_REACHABLE & FUTURE_DELIVERY)."""
    # Allow explicit refusal even inside a re-attempt flow.
    refusal = parser.extract_refusal_intent(text)
    if refusal is not None and not parser.extract_date_and_slot(text, now=now).raw_date_found:
        return handle_rto_turn(text=text, language=language, collected=collected)

    parsed = parser.extract_date_and_slot(text, now=now)
    updated = dict(collected)

    if parsed.raw_date_found:
        if parsed.target_date is None:
            start = today_ist(now)
            end = start + timedelta(days=3)
            return TurnDecision(
                reply_text=templates.invalid_date(
                    language, reason="BAD_DATE_FORMAT", start=start.isoformat(), end=end.isoformat()
                ),
                next_stage="AWAITING_DETAIL",
                collected=updated,
                intent="invalid_date",
                event_type="date_rejected",
                event_summary="Invalid date format provided",
            )
        try:
            valid_date = validate_reattempt_date(parsed.target_date, now=now)
        except TmsValidationError as exc:
            start = today_ist(now)
            end = start + timedelta(days=3)
            return TurnDecision(
                reply_text=templates.invalid_date(
                    language,
                    reason=exc.error_code or "BAD_DATE",
                    start=start.isoformat(),
                    end=end.isoformat(),
                ),
                next_stage="AWAITING_DETAIL",
                collected=updated,
                intent="invalid_date",
                event_type="date_rejected",
                event_summary=f"Date rejected: {exc.error_code}",
            )
        updated["date"] = valid_date.isoformat()

    if parsed.slot is not None:
        updated["slot"] = validate_slot(parsed.slot)

    missing_date = not updated.get("date")
    missing_slot = not updated.get("slot")
    if missing_date or missing_slot:
        return TurnDecision(
            reply_text=templates.ask_date_slot(
                language, missing_date=missing_date, missing_slot=missing_slot
            ),
            next_stage="AWAITING_DETAIL",
            collected=updated,
            intent="collect_slot",
        )

    target_date = str(updated["date"])
    slot = str(updated["slot"])
    summary = f"reattempt {target_date} {slot}"
    return TurnDecision(
        reply_text=templates.confirm_reattempt(language, target_date, slot),
        next_stage="AWAITING_CONFIRMATION",
        collected=updated,
        pending_action=PendingAction(
            action_type="reattempt",
            payload={"date": target_date, "slot": slot, "note": "Customer confirmed via chat"},
            summary=summary,
        ),
        confirmation_status="awaiting",
        intent="propose_reattempt",
    )


def handle_address_turn(
    *,
    text: str,
    language: str,
    collected: dict[str, Any],
    existing_address: dict[str, Any],
    pincode_checker: PincodeChecker,
) -> TurnDecision:
    """Collect, validate, and preserve address fields across correction turns."""
    parsed = parser.extract_address(text)
    updated = dict(collected)

    # Preserve previously captured valid fields when correcting only one field.
    if parsed.line1:
        updated["line1"] = parsed.line1
    if parsed.landmark:
        updated["landmark"] = parsed.landmark
    if parsed.city:
        updated["city"] = parsed.city
    elif not updated.get("city") and existing_address.get("city"):
        updated["city"] = existing_address["city"]

    # Validate pincode (format first, then live TMS serviceability).
    if parsed.pincode is not None:
        try:
            clean_pin = validate_pincode_format(parsed.pincode)
        except TmsValidationError:
            updated.pop("pincode", None)
            return TurnDecision(
                reply_text=templates.invalid_pincode(
                    language, parsed.pincode, reason="BAD_PINCODE_FORMAT"
                ),
                next_stage="AWAITING_VALID_PINCODE",
                collected=updated,
                intent="invalid_pincode",
                event_type="pincode_rejected",
                event_summary=f"Rejected invalid pincode format: {parsed.pincode}",
            )
        is_valid, is_serviceable = pincode_checker(clean_pin)
        if not is_valid:
            updated.pop("pincode", None)
            return TurnDecision(
                reply_text=templates.invalid_pincode(language, clean_pin, reason="INVALID_PINCODE"),
                next_stage="AWAITING_VALID_PINCODE",
                collected=updated,
                intent="invalid_pincode",
                event_type="pincode_rejected",
                event_summary=f"TMS marked pincode invalid: {clean_pin}",
            )
        if not is_serviceable:
            updated.pop("pincode", None)
            return TurnDecision(
                reply_text=templates.invalid_pincode(
                    language, clean_pin, reason="UNSERVICEABLE_PINCODE"
                ),
                next_stage="AWAITING_VALID_PINCODE",
                collected=updated,
                intent="unserviceable_pincode",
                event_type="pincode_rejected",
                event_summary=f"TMS marked pincode unserviceable: {clean_pin}",
            )
        updated["pincode"] = clean_pin

    # Check completeness of required address fields.
    missing: list[str] = []
    if not updated.get("line1"):
        missing.append("house/flat number & street")
    if not updated.get("landmark"):
        missing.append("landmark")
    if not updated.get("city"):
        missing.append("city")
    if not updated.get("pincode"):
        missing.append("6-digit pincode")

    if missing:
        next_stage = (
            "AWAITING_VALID_PINCODE" if "6-digit pincode" in missing else "AWAITING_DETAIL"
        )
        return TurnDecision(
            reply_text=templates.ask_missing_address(language, missing_fields=missing),
            next_stage=next_stage,
            collected=updated,
            intent="collect_address",
        )

    line1 = str(updated["line1"])
    landmark = str(updated["landmark"])
    city = str(updated["city"])
    pincode = str(updated["pincode"])
    return TurnDecision(
        reply_text=templates.confirm_address(language, line1, landmark, city, pincode),
        next_stage="AWAITING_CONFIRMATION",
        collected=updated,
        pending_action=PendingAction(
            action_type="address",
            payload={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            summary=f"address_update {pincode}",
        ),
        confirmation_status="awaiting",
        intent="propose_address",
    )


def handle_cod_turn(
    *,
    text: str,
    language: str,
    cod_amount: int,
    collected: dict[str, Any],
    now: datetime | None = None,
) -> TurnDecision:
    """Handle COD_NOT_READY: offer prepaid (never discounts) or re-attempt/RTO."""
    if parser.has_prepaid_intent(text):
        updated = {**collected, "mode": "prepaid"}
        return TurnDecision(
            reply_text=templates.confirm_prepaid(language, cod_amount),
            next_stage="AWAITING_CONFIRMATION",
            collected=updated,
            pending_action=PendingAction(
                action_type="payment_mode",
                payload={"mode": "prepaid"},
                summary="payment_mode prepaid",
            ),
            confirmation_status="awaiting",
            intent="propose_prepaid",
        )

    if parser.extract_refusal_intent(text) is not None:
        return handle_rto_turn(text=text, language=language, collected=collected)

    parsed_ds = parser.extract_date_and_slot(text, now=now)
    if parsed_ds.raw_date_found or parsed_ds.slot:
        return handle_reattempt_turn(text=text, language=language, collected=collected, now=now)

    return TurnDecision(
        reply_text=templates.ask_cod_preference(language, cod_amount),
        next_stage="AWAITING_DETAIL",
        collected=dict(collected),
        intent="clarify_cod",
    )


def handle_rto_turn(
    *,
    text: str,
    language: str,
    collected: dict[str, Any],
    now: datetime | None = None,
) -> TurnDecision:
    """Handle CUSTOMER_REFUSED: offer RTO calmly without pressuring."""
    parsed_ds = parser.extract_date_and_slot(text, now=now)
    if parsed_ds.raw_date_found or parsed_ds.slot:
        return handle_reattempt_turn(text=text, language=language, collected=collected, now=now)

    refusal = parser.extract_refusal_intent(text)
    if refusal is not None:
        reason = (
            "Customer says not ordered" if refusal == "never_ordered" else "Customer refused order"
        )
        updated = {**collected, "rto_reason": reason}
        return TurnDecision(
            reply_text=templates.confirm_rto(language),
            next_stage="AWAITING_CONFIRMATION",
            collected=updated,
            pending_action=PendingAction(
                action_type="rto",
                payload={"reason": reason},
                summary="rto",
            ),
            confirmation_status="awaiting",
            intent="propose_rto",
        )

    return TurnDecision(
        reply_text=templates.ask_refusal_preference(language),
        next_stage="AWAITING_DETAIL",
        collected=dict(collected),
        intent="clarify_refusal",
    )
