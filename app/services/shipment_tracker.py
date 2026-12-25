"""Shipment tracking, append-only timeline, and TMS reconciliation service (M4)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.core.logging import log_event, redact_value
from app.models.shipment import Shipment, ShipmentTimelineEvent
from app.schemas.tms import TmsNdrEvent, TmsShipment
from app.tms.client import TmsClient

logger = logging.getLogger(__name__)

# Canonical M4 timeline event names
EVT_NDR_RECEIVED = "NDR_RECEIVED"
EVT_CONVERSATION_STARTED = "CONVERSATION_STARTED"
EVT_CUSTOMER_CONTACTED = "CUSTOMER_CONTACTED"
EVT_CUSTOMER_RESPONSE_RECEIVED = "CUSTOMER_RESPONSE_RECEIVED"
EVT_REATTEMPT_SCHEDULED = "REATTEMPT_SCHEDULED"
EVT_ADDRESS_UPDATED = "ADDRESS_UPDATED"
EVT_PAYMENT_LINK_SENT = "PAYMENT_LINK_SENT"
EVT_RTO_CONFIRMED = "RTO_CONFIRMED"
EVT_CUSTOMER_OPTED_OUT = "CUSTOMER_OPTED_OUT"
EVT_HUMAN_REVIEW_REQUIRED = "HUMAN_REVIEW_REQUIRED"
EVT_WRITE_RECONCILED = "WRITE_RECONCILED"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _safe_metadata(data: dict[str, Any] | None) -> dict[str, Any]:
    cleaned = redact_value(data or {})
    return cleaned if isinstance(cleaned, dict) else {}


def _canonical_outcome_dedup_key(
    tenant_id: str,
    awb: str,
    event_type: str,
    detail_key: str,
) -> str:
    return f"{tenant_id}:{awb}:{event_type}:{detail_key}"[:160]


class ShipmentTracker:
    """Manages persistent ``Shipment`` records and append-only timeline events."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_shipment(
        self,
        awb: str,
        *,
        tenant_id: str | None = None,
    ) -> Shipment | None:
        """Fetch tracked shipment by AWB (optionally scoped to a tenant)."""
        stmt = select(Shipment).where(Shipment.awb == awb.strip())
        if tenant_id is not None:
            stmt = stmt.where(Shipment.tenant_id == tenant_id)
        stmt = stmt.order_by(desc(Shipment.updated_at))
        return self.session.execute(stmt).scalars().first()

    def list_shipments(
        self,
        *,
        ndr_status: str | None = None,
        final_outcome: str | None = None,
        ndr_reason: str | None = None,
        contact_status: str | None = None,
        awb: str | None = None,
        search: str | None = None,
        tenant_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Shipment]:
        """List tracked shipments with optional filters."""
        stmt = select(Shipment)
        if tenant_id:
            stmt = stmt.where(Shipment.tenant_id == tenant_id)
        if ndr_status:
            stmt = stmt.where(Shipment.ndr_status == ndr_status.strip().lower())
        if final_outcome:
            stmt = stmt.where(Shipment.final_outcome == final_outcome.strip().upper())
        if ndr_reason:
            stmt = stmt.where(Shipment.ndr_reason == ndr_reason.strip().upper())
        if contact_status:
            stmt = stmt.where(Shipment.contact_status == contact_status.strip().lower())
        if awb:
            stmt = stmt.where(Shipment.awb == awb.strip())
        if search:
            term = f"%{search.strip()}%"
            stmt = stmt.where(Shipment.awb.ilike(term))
        stmt = stmt.order_by(desc(Shipment.updated_at)).offset(offset).limit(limit)
        return list(self.session.execute(stmt).scalars().all())

    def count_shipments(
        self,
        *,
        ndr_status: str | None = None,
        final_outcome: str | None = None,
        ndr_reason: str | None = None,
        contact_status: str | None = None,
        awb: str | None = None,
        search: str | None = None,
        tenant_id: str | None = None,
    ) -> int:
        """Return total matching tracked shipments for real pagination."""
        stmt = select(func.count(Shipment.id))
        if tenant_id:
            stmt = stmt.where(Shipment.tenant_id == tenant_id)
        if ndr_status:
            stmt = stmt.where(Shipment.ndr_status == ndr_status.strip().lower())
        if final_outcome:
            stmt = stmt.where(Shipment.final_outcome == final_outcome.strip().upper())
        if ndr_reason:
            stmt = stmt.where(Shipment.ndr_reason == ndr_reason.strip().upper())
        if contact_status:
            stmt = stmt.where(Shipment.contact_status == contact_status.strip().lower())
        if awb:
            stmt = stmt.where(Shipment.awb == awb.strip())
        if search:
            term = f"%{search.strip()}%"
            stmt = stmt.where(Shipment.awb.ilike(term))
        return int(self.session.execute(stmt).scalar() or 0)

    def get_timeline(self, shipment_id: str) -> list[ShipmentTimelineEvent]:
        """Return ordered append-only timeline events for a shipment."""
        stmt = (
            select(ShipmentTimelineEvent)
            .where(ShipmentTimelineEvent.shipment_id == shipment_id)
            .order_by(ShipmentTimelineEvent.occurred_at.asc(), ShipmentTimelineEvent.id.asc())
        )
        return list(self.session.execute(stmt).scalars().all())

    def record_event(
        self,
        *,
        shipment: Shipment,
        event_type: str,
        conversation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        dedup_key: str | None = None,
        occurred_at: datetime | None = None,
    ) -> ShipmentTimelineEvent | None:
        """Append one timeline event idempotently (skipped if ``dedup_key`` exists)."""
        if dedup_key is not None:
            key = dedup_key[:160]
            existing = self.session.execute(
                select(ShipmentTimelineEvent).where(ShipmentTimelineEvent.dedup_key == key)
            ).scalar_one_or_none()
            if existing is not None:
                return None
        else:
            key = None

        safe_meta = _safe_metadata(metadata)
        event = ShipmentTimelineEvent(
            tenant_id=shipment.tenant_id,
            shipment_id=shipment.id,
            awb=shipment.awb,
            conversation_id=conversation_id,
            event_type=event_type,
            dedup_key=key,
            metadata_json=safe_meta,
            occurred_at=occurred_at or _utcnow(),
        )
        self.session.add(event)
        self.session.flush()
        log_event(
            logger,
            logging.INFO,
            "shipment_timeline_event",
            awb=shipment.awb,
            event_type=event_type,
            conversation_id=conversation_id,
        )
        return event

    def upsert_from_ndr(
        self,
        *,
        tenant_id: str,
        ndr: TmsNdrEvent,
        conversation_id: str | None = None,
    ) -> Shipment:
        """Create or update a tracked shipment from an ingested TMS NDR event."""
        shipment = self.get_shipment(ndr.awb, tenant_id=tenant_id)
        if shipment is None:
            shipment = Shipment(
                tenant_id=tenant_id,
                awb=ndr.awb,
                ndr_id=ndr.ndr_id,
                brand=ndr.brand,
                city=ndr.address.city,
                ndr_reason=ndr.reason_code,
                ndr_status="open",
                contact_status="pending",
                conversation_id=conversation_id,
                payment_mode=ndr.payment_mode,
                address_pincode=ndr.address.pincode,
                tms_status="NDR",
            )
            self.session.add(shipment)
            self.session.flush()
        else:
            shipment.ndr_id = ndr.ndr_id or shipment.ndr_id
            shipment.ndr_reason = ndr.reason_code
            if conversation_id is not None:
                shipment.conversation_id = conversation_id
            self.session.flush()

        self.record_event(
            shipment=shipment,
            event_type=EVT_NDR_RECEIVED,
            conversation_id=conversation_id,
            metadata={
                "ndr_id": ndr.ndr_id,
                "reason_code": ndr.reason_code,
                "attempt_no": ndr.attempt_no,
                "payment_mode": ndr.payment_mode,
            },
            dedup_key=_canonical_outcome_dedup_key(
                tenant_id, ndr.awb, EVT_NDR_RECEIVED, ndr.ndr_id
            ),
            occurred_at=ndr.attempted_at,
        )
        return shipment

    def mark_conversation_started(
        self,
        *,
        shipment: Shipment,
        conversation_id: str,
        language: str,
        contacted: bool,
    ) -> None:
        """Record conversation start and (if message sent) customer contacted event."""
        shipment.conversation_id = conversation_id
        self.record_event(
            shipment=shipment,
            event_type=EVT_CONVERSATION_STARTED,
            conversation_id=conversation_id,
            metadata={"language": language, "ndr_reason": shipment.ndr_reason},
            dedup_key=_canonical_outcome_dedup_key(
                shipment.tenant_id, shipment.awb, EVT_CONVERSATION_STARTED, conversation_id
            ),
        )
        if contacted:
            if shipment.contact_status == "pending":
                shipment.contact_status = "contacted"
            self.record_event(
                shipment=shipment,
                event_type=EVT_CUSTOMER_CONTACTED,
                conversation_id=conversation_id,
                metadata={"language": language},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id, shipment.awb, EVT_CUSTOMER_CONTACTED, conversation_id
                ),
            )
        self.session.flush()

    def record_customer_response(
        self,
        *,
        shipment: Shipment,
        conversation_id: str,
        message_id: int,
        language: str,
    ) -> None:
        """Record receipt of a customer message (no raw PII stored in metadata)."""
        if shipment.contact_status in {"pending", "no_reply"}:
            shipment.contact_status = "contacted"
        self.record_event(
            shipment=shipment,
            event_type=EVT_CUSTOMER_RESPONSE_RECEIVED,
            conversation_id=conversation_id,
            metadata={"message_id": message_id, "language": language},
            dedup_key=_canonical_outcome_dedup_key(
                shipment.tenant_id,
                shipment.awb,
                EVT_CUSTOMER_RESPONSE_RECEIVED,
                str(message_id),
            ),
        )
        self.session.flush()

    def apply_verified_write(
        self,
        *,
        shipment: Shipment,
        conversation_id: str | None,
        action_type: str,
        payload: dict[str, Any],
        tms_result: dict[str, Any],
        now: datetime | None = None,
    ) -> None:
        """Update shipment status strictly from a verified TMS write response."""
        ts = now or _utcnow()
        shipment.conversation_id = conversation_id or shipment.conversation_id
        shipment.tms_status = str(tms_result.get("status", shipment.tms_status))
        shipment.last_synced_at = ts

        if action_type == "reattempt":
            next_attempt = tms_result.get("next_attempt") or {}
            r_date = str(next_attempt.get("date") or payload.get("date", ""))
            r_slot = str(next_attempt.get("slot") or payload.get("slot", ""))
            shipment.reattempt_date = r_date or shipment.reattempt_date
            shipment.reattempt_slot = r_slot or shipment.reattempt_slot
            shipment.ndr_status = "closed"
            shipment.final_outcome = "REATTEMPT_SCHEDULED"
            shipment.resolved_at = ts
            self.record_event(
                shipment=shipment,
                event_type=EVT_REATTEMPT_SCHEDULED,
                conversation_id=conversation_id,
                metadata={"date": r_date, "slot": r_slot, "tms_status": shipment.tms_status},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id,
                    shipment.awb,
                    EVT_REATTEMPT_SCHEDULED,
                    f"{r_date}:{r_slot}",
                ),
            )
        elif action_type == "address":
            addr = tms_result.get("address") or {}
            pincode = str(addr.get("pincode") or payload.get("pincode", ""))
            shipment.address_updated = True
            shipment.address_pincode = pincode or shipment.address_pincode
            shipment.ndr_status = "closed"
            shipment.final_outcome = "ADDRESS_UPDATED"
            shipment.resolved_at = ts
            self.record_event(
                shipment=shipment,
                event_type=EVT_ADDRESS_UPDATED,
                conversation_id=conversation_id,
                metadata={"pincode": pincode, "tms_status": shipment.tms_status},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id, shipment.awb, EVT_ADDRESS_UPDATED, pincode
                ),
            )
        elif action_type == "payment_mode":
            mode = str(tms_result.get("payment_mode") or "PREPAID_PENDING")
            link = tms_result.get("payment_link")
            shipment.payment_mode = mode
            if link:
                shipment.payment_link = str(link)
            shipment.ndr_status = "closed"
            shipment.final_outcome = "PREPAID_PENDING"
            shipment.resolved_at = ts
            self.record_event(
                shipment=shipment,
                event_type=EVT_PAYMENT_LINK_SENT,
                conversation_id=conversation_id,
                metadata={
                    "payment_mode": mode,
                    "has_payment_link": bool(link),
                    "tms_status": shipment.tms_status,
                },
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id, shipment.awb, EVT_PAYMENT_LINK_SENT, mode
                ),
            )
        elif action_type == "rto":
            shipment.rto_status = "confirmed"
            shipment.reattempt_date = None
            shipment.reattempt_slot = None
            shipment.ndr_status = "closed"
            shipment.final_outcome = "RTO_CONFIRMED"
            shipment.resolved_at = ts
            self.record_event(
                shipment=shipment,
                event_type=EVT_RTO_CONFIRMED,
                conversation_id=conversation_id,
                metadata={
                    "reason": str(payload.get("reason", "Customer refused")),
                    "tms_status": shipment.tms_status,
                },
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id, shipment.awb, EVT_RTO_CONFIRMED, "confirmed"
                ),
            )
        elif action_type == "opt_out":
            shipment.opted_out = True
            shipment.contact_status = "opted_out"
            shipment.ndr_status = "closed"
            shipment.final_outcome = "OPTED_OUT"
            shipment.resolved_at = ts
            self.record_event(
                shipment=shipment,
                event_type=EVT_CUSTOMER_OPTED_OUT,
                conversation_id=conversation_id,
                metadata={"tms_synced": True},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id, shipment.awb, EVT_CUSTOMER_OPTED_OUT, "opted_out"
                ),
            )
        self.session.flush()

    def mark_local_opt_out(
        self,
        *,
        shipment: Shipment,
        conversation_id: str | None,
        tms_synced: bool,
    ) -> None:
        """Record opt-out locally even when TMS sync failed (flagging ops sync)."""
        shipment.opted_out = True
        shipment.contact_status = "opted_out"
        shipment.ndr_status = "closed" if tms_synced else "open"
        shipment.final_outcome = "OPTED_OUT"
        shipment.resolved_at = _utcnow() if tms_synced else shipment.resolved_at
        self.record_event(
            shipment=shipment,
            event_type=EVT_CUSTOMER_OPTED_OUT,
            conversation_id=conversation_id,
            metadata={"tms_synced": tms_synced},
            dedup_key=_canonical_outcome_dedup_key(
                shipment.tenant_id, shipment.awb, EVT_CUSTOMER_OPTED_OUT, "opted_out"
            ),
        )
        if not tms_synced:
            self.record_event(
                shipment=shipment,
                event_type=EVT_HUMAN_REVIEW_REQUIRED,
                conversation_id=conversation_id,
                metadata={"reason": "opt_out_tms_sync_failed"},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id,
                    shipment.awb,
                    EVT_HUMAN_REVIEW_REQUIRED,
                    "opt_out_tms_sync_failed",
                ),
            )
        self.session.flush()

    def mark_human_review(
        self,
        *,
        shipment: Shipment,
        conversation_id: str | None,
        reason: str,
        outcome: str = "NEEDS_HUMAN_REVIEW",
        contact_status: str | None = None,
    ) -> None:
        """Flag shipment for human review WITHOUT falsely marking it rescued."""
        shipment.final_outcome = outcome
        shipment.ndr_status = "open"
        if contact_status is not None:
            shipment.contact_status = contact_status
        self.record_event(
            shipment=shipment,
            event_type=EVT_HUMAN_REVIEW_REQUIRED,
            conversation_id=conversation_id,
            metadata={"reason": reason, "outcome": outcome},
            dedup_key=_canonical_outcome_dedup_key(
                shipment.tenant_id,
                shipment.awb,
                EVT_HUMAN_REVIEW_REQUIRED,
                f"{outcome}:{reason}"[:80],
            ),
        )
        self.session.flush()

    def sync_from_tms(
        self,
        *,
        shipment: Shipment,
        tms_client: TmsClient,
    ) -> TmsShipment:
        """Reconcile local shipment & timeline against authoritative TMS state."""
        remote = tms_client.get_shipment(shipment.awb)
        now = _utcnow()
        changed = False

        shipment.tms_status = remote.status
        shipment.payment_mode = remote.payment_mode
        if remote.payment_link:
            shipment.payment_link = remote.payment_link
        if remote.address.pincode:
            if shipment.address_pincode and shipment.address_pincode != remote.address.pincode:
                shipment.address_updated = True
            shipment.address_pincode = remote.address.pincode

        if remote.next_attempt is not None:
            r_date = remote.next_attempt.date.isoformat()
            r_slot = remote.next_attempt.slot
            if shipment.reattempt_date != r_date or shipment.reattempt_slot != r_slot:
                changed = True
            shipment.reattempt_date = r_date
            shipment.reattempt_slot = r_slot
            shipment.ndr_status = "closed"
            shipment.final_outcome = shipment.final_outcome or "REATTEMPT_SCHEDULED"
            shipment.resolved_at = shipment.resolved_at or now
            self.record_event(
                shipment=shipment,
                event_type=EVT_REATTEMPT_SCHEDULED,
                conversation_id=shipment.conversation_id,
                metadata={"date": r_date, "slot": r_slot, "source": "tms_sync"},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id,
                    shipment.awb,
                    EVT_REATTEMPT_SCHEDULED,
                    f"{r_date}:{r_slot}",
                ),
            )

        if remote.status.upper() == "RTO_CONFIRMED":
            if shipment.rto_status != "confirmed":
                changed = True
            shipment.rto_status = "confirmed"
            shipment.reattempt_date = None
            shipment.reattempt_slot = None
            shipment.ndr_status = "closed"
            shipment.final_outcome = "RTO_CONFIRMED"
            shipment.resolved_at = shipment.resolved_at or now
            self.record_event(
                shipment=shipment,
                event_type=EVT_RTO_CONFIRMED,
                conversation_id=shipment.conversation_id,
                metadata={"source": "tms_sync"},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id, shipment.awb, EVT_RTO_CONFIRMED, "confirmed"
                ),
            )

        if remote.payment_mode.upper() in {"PREPAID_PENDING", "PREPAID"}:
            if shipment.final_outcome in {None, "NEEDS_HUMAN_REVIEW"}:
                changed = True
                shipment.final_outcome = "PREPAID_PENDING"
            shipment.ndr_status = "closed"
            shipment.resolved_at = shipment.resolved_at or now
            self.record_event(
                shipment=shipment,
                event_type=EVT_PAYMENT_LINK_SENT,
                conversation_id=shipment.conversation_id,
                metadata={
                    "payment_mode": remote.payment_mode,
                    "has_payment_link": bool(remote.payment_link),
                    "source": "tms_sync",
                },
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id,
                    shipment.awb,
                    EVT_PAYMENT_LINK_SENT,
                    remote.payment_mode,
                ),
            )

        if remote.opted_out:
            if not shipment.opted_out:
                changed = True
            shipment.opted_out = True
            shipment.contact_status = "opted_out"
            shipment.ndr_status = "closed"
            shipment.final_outcome = "OPTED_OUT"
            shipment.resolved_at = shipment.resolved_at or now
            self.record_event(
                shipment=shipment,
                event_type=EVT_CUSTOMER_OPTED_OUT,
                conversation_id=shipment.conversation_id,
                metadata={"tms_synced": True, "source": "tms_sync"},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id, shipment.awb, EVT_CUSTOMER_OPTED_OUT, "opted_out"
                ),
            )

        # Backfill ADDRESS_UPDATED from remote TMS timeline if present and not yet recorded
        for entry in remote.timeline:
            if entry.event.upper() == "ADDRESS_UPDATED":
                shipment.address_updated = True
                if shipment.final_outcome in {None, "NEEDS_HUMAN_REVIEW"}:
                    shipment.final_outcome = "ADDRESS_UPDATED"
                    shipment.ndr_status = "closed"
                    shipment.resolved_at = shipment.resolved_at or now
                    changed = True
                self.record_event(
                    shipment=shipment,
                    event_type=EVT_ADDRESS_UPDATED,
                    conversation_id=shipment.conversation_id,
                    metadata={"pincode": remote.address.pincode, "source": "tms_sync"},
                    dedup_key=_canonical_outcome_dedup_key(
                        shipment.tenant_id,
                        shipment.awb,
                        EVT_ADDRESS_UPDATED,
                        remote.address.pincode,
                    ),
                    occurred_at=entry.at,
                )

        if changed:
            self.record_event(
                shipment=shipment,
                event_type=EVT_WRITE_RECONCILED,
                conversation_id=shipment.conversation_id,
                metadata={"tms_status": remote.status},
                dedup_key=_canonical_outcome_dedup_key(
                    shipment.tenant_id,
                    shipment.awb,
                    EVT_WRITE_RECONCILED,
                    f"{remote.status}:{remote.payment_mode}:{remote.opted_out}",
                ),
            )

        shipment.last_synced_at = now
        self.session.flush()
        return remote
