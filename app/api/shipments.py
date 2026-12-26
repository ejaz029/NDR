"""REST endpoints for tracked shipments, append-only timelines, and TMS sync (M4).

Note: Does not alter existing ``/api/eval/*`` evaluator endpoints.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import OpsUser, require_api_auth, require_operator_api_auth
from app.models.conversation import Conversation
from app.schemas.shipment import (
    ConversationMessageOut,
    ShipmentConversationOut,
    ShipmentConversationsResponse,
    ShipmentDetailOut,
    ShipmentListOut,
    ShipmentSummaryOut,
    ShipmentTimelineEventOut,
)
from app.services.shipment_tracker import ShipmentTracker
from app.services.state_manager import StateManager
from app.tms.exceptions import TmsError, TmsNotFoundError

router = APIRouter(
    prefix="/api/shipments",
    tags=["shipments"],
    dependencies=[Depends(require_api_auth)],
)


def _get_db(request: Request):
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


@router.get("", response_model=ShipmentListOut)
def list_shipments(
    request: Request,
    status: str | None = Query(default=None, description="Filter by ndr_status (open|closed)"),
    outcome: str | None = Query(default=None, description="Filter by final_outcome"),
    reason_code: str | None = Query(default=None, description="Filter by ndr_reason"),
    contact_status: str | None = Query(default=None, description="Filter by contact_status"),
    awb: str | None = Query(default=None, description="Exact AWB lookup"),
    search: str | None = Query(default=None, description="Case-insensitive AWB substring search"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(_get_db),  # noqa: B008
    user: OpsUser = Depends(require_api_auth),  # noqa: B008
) -> ShipmentListOut:
    """List tracked shipments with optional status, outcome, and reason filters."""
    tracker = ShipmentTracker(session)
    total = tracker.count_shipments(
        ndr_status=status,
        final_outcome=outcome,
        ndr_reason=reason_code,
        contact_status=contact_status,
        awb=awb,
        search=search,
    )
    items = tracker.list_shipments(
        ndr_status=status,
        final_outcome=outcome,
        ndr_reason=reason_code,
        contact_status=contact_status,
        awb=awb,
        search=search,
        limit=limit,
        offset=offset,
    )
    out_items = []
    for item in items:
        summary = ShipmentSummaryOut.model_validate(item)
        if user.is_reviewer and summary.payment_link:
            summary = summary.model_copy(update={"payment_link": "[HIDDEN_IN_REVIEWER_DEMO]"})
        out_items.append(summary)
    return ShipmentListOut(total=total, items=out_items)


@router.get("/{awb}", response_model=ShipmentDetailOut)
def get_shipment_detail(
    awb: str,
    tenant_id: str | None = Query(default=None),
    session: Session = Depends(_get_db),  # noqa: B008
    user: OpsUser = Depends(require_api_auth),  # noqa: B008
) -> ShipmentDetailOut:
    """Retrieve a tracked shipment and its ordered append-only event timeline."""
    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb, tenant_id=tenant_id)
    if shipment is None:
        raise HTTPException(status_code=404, detail=f"Tracked shipment '{awb}' not found.")
    events = tracker.get_timeline(shipment.id)
    base = ShipmentSummaryOut.model_validate(shipment).model_dump()
    if user.is_reviewer and base.get("payment_link"):
        base["payment_link"] = "[HIDDEN_IN_REVIEWER_DEMO]"
    return ShipmentDetailOut(
        **base,
        timeline=[ShipmentTimelineEventOut.model_validate(e) for e in events],
    )


@router.get("/{awb}/conversations", response_model=ShipmentConversationsResponse)
def get_shipment_conversations(
    awb: str,
    request: Request,
    tenant_id: str | None = Query(default=None),
    session: Session = Depends(_get_db),  # noqa: B008
    user: OpsUser = Depends(require_api_auth),  # noqa: B008
) -> ShipmentConversationsResponse:
    """Retrieve linked conversations and ordered message history for a shipment."""
    stmt = select(Conversation).where(Conversation.awb == awb.strip())
    if tenant_id:
        stmt = stmt.where(Conversation.tenant_id == tenant_id)
    stmt = stmt.order_by(Conversation.created_at.asc())
    conversations = list(session.execute(stmt).scalars().all())
    if not conversations:
        raise HTTPException(status_code=404, detail=f"No conversations found for AWB '{awb}'.")

    state = StateManager(session, request.app.state.key_vault)
    out: list[ShipmentConversationOut] = []
    for conv in conversations:
        msgs = state.list_messages(conv.id)
        out.append(
            ShipmentConversationOut(
                conversation_id=conv.id,
                awb=conv.awb,
                reason_code=conv.reason_code,
                language=conv.language,
                stage=conv.stage,
                confirmation_status=conv.confirmation_status,
                final_outcome=conv.final_outcome,
                reminder_count=conv.reminder_count,
                created_at=conv.created_at,
                updated_at=conv.updated_at,
                closed_at=conv.closed_at,
                messages=[
                    ConversationMessageOut(
                        id=m.id,
                        direction=m.direction,
                        sender=m.sender,
                        body=(
                            re.sub(r"https?://\S+", "[LINK_HIDDEN_IN_DEMO]", m.body_redacted)
                            if user.is_reviewer
                            else m.body_redacted
                        ),
                        language=m.language,
                        intent=m.intent,
                        created_at=m.created_at,
                    )
                    for m in msgs
                ],
            )
        )
    return ShipmentConversationsResponse(awb=awb.strip(), conversations=out)


@router.post("/{awb}/sync", response_model=ShipmentDetailOut)
def sync_shipment_with_tms(
    awb: str,
    request: Request,
    tenant_id: str | None = Query(default=None),
    session: Session = Depends(_get_db),  # noqa: B008
    _: OpsUser = Depends(require_operator_api_auth),  # noqa: B008
) -> ShipmentDetailOut:
    """Reconcile a tracked shipment against authoritative TMS state."""
    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb, tenant_id=tenant_id)
    if shipment is None:
        raise HTTPException(status_code=404, detail=f"Tracked shipment '{awb}' not found.")

    state = StateManager(session, request.app.state.key_vault)
    api_key = state.get_tenant_api_key(shipment.tenant_id)
    try:
        with request.app.state.tms_client_factory(api_key) as client:
            tracker.sync_from_tms(shipment=shipment, tms_client=client)
        session.commit()
    except TmsNotFoundError as exc:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TmsError as exc:
        session.rollback()
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    events = tracker.get_timeline(shipment.id)
    base = ShipmentSummaryOut.model_validate(shipment).model_dump()
    return ShipmentDetailOut(
        **base,
        timeline=[ShipmentTimelineEventOut.model_validate(e) for e in events],
    )
