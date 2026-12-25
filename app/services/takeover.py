"""Human takeover and operator intervention workflow service (M5)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.logging import redact_text
from app.models.conversation import Conversation
from app.models.shipment import Shipment
from app.services.shipment_tracker import ShipmentTracker
from app.services.state_manager import StateManager

EVT_HUMAN_TAKEOVER = "HUMAN_TAKEOVER"
EVT_HUMAN_REPLY_SENT = "HUMAN_REPLY_SENT"
EVT_RELEASED_TO_AGENT = "RELEASED_TO_AGENT"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class TakeoverService:
    """Manages operator ownership transitions and timeline auditing."""

    def __init__(self, session: Session, state: StateManager) -> None:
        self.session = session
        self.state = state
        self.tracker = ShipmentTracker(session)

    def flag_for_review(
        self,
        *,
        shipment: Shipment,
        conversation: Conversation | None,
        operator: str,
        note: str = "",
    ) -> None:
        """Mark a shipment for human review without closing or falsely rescuing it."""
        clean_note = redact_text(note.strip())[:300]
        shipment.final_outcome = "NEEDS_HUMAN_REVIEW"
        shipment.ndr_status = "open"
        conv_id = conversation.id if conversation is not None else shipment.conversation_id
        self.tracker.record_event(
            shipment=shipment,
            event_type="HUMAN_REVIEW_REQUIRED",
            conversation_id=conv_id,
            metadata={
                "reason": "operator_flagged",
                "operator": operator,
                "note": clean_note or "Flagged for human review",
            },
            dedup_key=f"{shipment.tenant_id}:{shipment.awb}:FLAG:{uuid4().hex[:12]}",
        )
        if conversation is not None:
            conversation.final_outcome = "NEEDS_HUMAN_REVIEW"
            self.state.add_event(
                conversation_id=conversation.id,
                awb=shipment.awb,
                event_type="flagged_for_review",
                summary=f"Flagged for human review by {operator}.",
            )
        self.session.commit()

    def take_over(
        self,
        *,
        shipment: Shipment,
        conversation: Conversation,
        operator: str,
    ) -> None:
        """Transfer conversation ownership from automated agent to an operator."""
        now = _utcnow()
        conversation.owner_mode = "human"
        conversation.assigned_operator = operator
        conversation.taken_over_at = now
        if shipment.ndr_status == "open" and shipment.final_outcome is None:
            shipment.final_outcome = "NEEDS_HUMAN_REVIEW"

        self.tracker.record_event(
            shipment=shipment,
            event_type=EVT_HUMAN_TAKEOVER,
            conversation_id=conversation.id,
            metadata={"operator": operator, "owner_mode": "human"},
            dedup_key=f"{shipment.tenant_id}:{shipment.awb}:TAKEOVER:{uuid4().hex[:12]}",
        )
        self.state.add_event(
            conversation_id=conversation.id,
            awb=shipment.awb,
            event_type="human_takeover",
            summary=f"Conversation taken over by operator {operator}.",
        )
        self.session.commit()

    def send_operator_reply(
        self,
        *,
        shipment: Shipment,
        conversation: Conversation,
        operator: str,
        text: str,
    ) -> None:
        """Persist an operator message (requires active human takeover)."""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Reply message cannot be empty.")
        if len(cleaned) > 1000:
            raise ValueError("Reply message exceeds 1000 characters.")
        if conversation.owner_mode != "human":
            raise PermissionError("Take over the conversation before sending an operator reply.")

        msg = self.state.add_message(
            conversation_id=conversation.id,
            direction="outbound",
            sender="human_agent",
            body=cleaned,
            language=conversation.language,
            intent="operator_reply",
        )
        self.tracker.record_event(
            shipment=shipment,
            event_type=EVT_HUMAN_REPLY_SENT,
            conversation_id=conversation.id,
            metadata={"operator": operator, "message_id": msg.id},
            dedup_key=f"{shipment.tenant_id}:{shipment.awb}:HUMAN_REPLY:{msg.id}",
        )
        self.session.commit()

    def release_to_agent(
        self,
        *,
        shipment: Shipment,
        conversation: Conversation,
        operator: str,
    ) -> None:
        """Return conversation ownership back to the automated agent."""
        conversation.owner_mode = "bot"
        conversation.assigned_operator = None
        conversation.taken_over_at = None

        self.tracker.record_event(
            shipment=shipment,
            event_type=EVT_RELEASED_TO_AGENT,
            conversation_id=conversation.id,
            metadata={"operator": operator, "owner_mode": "bot"},
            dedup_key=f"{shipment.tenant_id}:{shipment.awb}:RELEASE:{uuid4().hex[:12]}",
        )
        self.state.add_event(
            conversation_id=conversation.id,
            awb=shipment.awb,
            event_type="released_to_agent",
            summary=f"Conversation released back to agent by operator {operator}.",
        )
        self.session.commit()
