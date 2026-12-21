"""Reconciliation helpers for ambiguous TMS write outcomes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.schemas.tms import TmsShipment, TmsWriteResponse


def _norm(value: str | None) -> str:
    return (value or "").strip().lower()


def is_write_applied(
    action_type: str,
    payload: Mapping[str, Any],
    shipment: TmsShipment,
) -> bool:
    """Check whether an intended write is already reflected in remote TMS state.

    Field comparisons match the verified sandbox responses:
    - ``reattempt``: ``next_attempt.date`` & ``next_attempt.slot`` match payload.
    - ``address``: ``line1``, ``landmark``, ``city``, and ``pincode`` match.
    - ``payment_mode``: ``payment_mode`` is ``PREPAID_PENDING`` or ``PREPAID``.
    - ``rto``: ``status`` is ``RTO_CONFIRMED``.
    - ``opt_out``: ``opted_out`` is ``True``.
    """
    if action_type == "reattempt":
        if shipment.next_attempt is None:
            return False
        return (
            shipment.next_attempt.date.isoformat() == str(payload.get("date", "")).strip()
            and shipment.next_attempt.slot == str(payload.get("slot", "")).strip().lower()
        )
    if action_type == "address":
        return (
            _norm(shipment.address.line1) == _norm(payload.get("line1"))
            and _norm(shipment.address.landmark) == _norm(payload.get("landmark"))
            and _norm(shipment.address.city) == _norm(payload.get("city"))
            and _norm(shipment.address.pincode) == _norm(payload.get("pincode"))
        )
    if action_type == "payment_mode":
        return shipment.payment_mode.upper() in {"PREPAID_PENDING", "PREPAID"}
    if action_type == "rto":
        return shipment.status.upper() == "RTO_CONFIRMED"
    if action_type == "opt_out":
        return shipment.opted_out is True
    return False


def write_response_from_shipment(shipment: TmsShipment) -> TmsWriteResponse:
    """Convert a reconciled ``TmsShipment`` into a ``TmsWriteResponse``."""
    return TmsWriteResponse(
        awb=shipment.awb,
        status=shipment.status,
        next_attempt=shipment.next_attempt,
        address=shipment.address,
        payment_mode=shipment.payment_mode,
        payment_link=shipment.payment_link,
        opted_out=shipment.opted_out,
    )
