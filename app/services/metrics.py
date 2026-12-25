"""Live operational dashboard metrics computed directly from database records."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from app.models.conversation import Conversation
from app.models.shipment import Shipment, ShipmentTimelineEvent

RESCUED_OUTCOMES = ("REATTEMPT_SCHEDULED", "ADDRESS_UPDATED", "PREPAID_PENDING")
REVIEW_OUTCOMES = ("NEEDS_HUMAN_REVIEW", "NO_REPLY")


@dataclass(slots=True)
class DashboardMetrics:
    """Aggregated KPI metrics strictly derived from persisted database rows."""

    total_ndrs: int
    customers_contacted: int
    rescued_shipments: int
    rescue_pct: float
    reattempts_scheduled: int
    address_corrections: int
    prepaid_conversions: int
    rto_confirmations: int
    opted_out: int
    pending_human_review: int
    avg_resolution_minutes: float | None
    reason_breakdown: list[tuple[str, int]]
    recent_events: list[ShipmentTimelineEvent]


def compute_dashboard_metrics(session: Session) -> DashboardMetrics:
    """Compute all live Operations Console KPIs from SQLAlchemy tables."""
    total_ndrs = int(session.execute(select(func.count(Shipment.id))).scalar() or 0)

    customers_contacted = int(
        session.execute(
            select(func.count(Shipment.id)).where(
                Shipment.contact_status.in_(("contacted", "no_reply", "opted_out"))
            )
        ).scalar()
        or 0
    )

    reattempts = int(
        session.execute(
            select(func.count(Shipment.id)).where(Shipment.final_outcome == "REATTEMPT_SCHEDULED")
        ).scalar()
        or 0
    )
    address_corrections = int(
        session.execute(
            select(func.count(Shipment.id)).where(Shipment.final_outcome == "ADDRESS_UPDATED")
        ).scalar()
        or 0
    )
    prepaid = int(
        session.execute(
            select(func.count(Shipment.id)).where(Shipment.final_outcome == "PREPAID_PENDING")
        ).scalar()
        or 0
    )
    rto = int(
        session.execute(
            select(func.count(Shipment.id)).where(Shipment.final_outcome == "RTO_CONFIRMED")
        ).scalar()
        or 0
    )
    opted_out = int(
        session.execute(
            select(func.count(Shipment.id)).where(Shipment.final_outcome == "OPTED_OUT")
        ).scalar()
        or 0
    )

    rescued = reattempts + address_corrections + prepaid
    rescue_pct = round(100.0 * rescued / customers_contacted, 1) if customers_contacted > 0 else 0.0

    human_owned_open_ids = (
        select(Conversation.id).where(Conversation.owner_mode == "human").scalar_subquery()
    )
    pending_review = int(
        session.execute(
            select(func.count(Shipment.id)).where(
                or_(
                    Shipment.final_outcome.in_(REVIEW_OUTCOMES),
                    (
                        (Shipment.ndr_status == "open")
                        & (Shipment.conversation_id.in_(human_owned_open_ids))
                    ),
                )
            )
        ).scalar()
        or 0
    )

    resolved_rows = session.execute(
        select(Shipment.created_at, Shipment.resolved_at).where(Shipment.resolved_at.is_not(None))
    ).all()
    if resolved_rows:
        durations = [
            max(0.0, (resolved_at - created_at).total_seconds() / 60.0)
            for created_at, resolved_at in resolved_rows
            if created_at is not None and resolved_at is not None
        ]
        avg_minutes = round(sum(durations) / len(durations), 1) if durations else None
    else:
        avg_minutes = None

    reason_rows = session.execute(
        select(Shipment.ndr_reason, func.count(Shipment.id))
        .group_by(Shipment.ndr_reason)
        .order_by(desc(func.count(Shipment.id)))
    ).all()
    reason_breakdown = [(str(reason), int(count)) for reason, count in reason_rows]

    recent_events = list(
        session.execute(
            select(ShipmentTimelineEvent)
            .order_by(desc(ShipmentTimelineEvent.occurred_at), desc(ShipmentTimelineEvent.id))
            .limit(12)
        )
        .scalars()
        .all()
    )

    return DashboardMetrics(
        total_ndrs=total_ndrs,
        customers_contacted=customers_contacted,
        rescued_shipments=rescued,
        rescue_pct=rescue_pct,
        reattempts_scheduled=reattempts,
        address_corrections=address_corrections,
        prepaid_conversions=prepaid,
        rto_confirmations=rto,
        opted_out=opted_out,
        pending_human_review=pending_review,
        avg_resolution_minutes=avg_minutes,
        reason_breakdown=reason_breakdown,
        recent_events=recent_events,
    )
