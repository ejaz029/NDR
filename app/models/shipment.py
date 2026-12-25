"""Persistent shipment tracking and append-only event timeline models (M4).

Uses portable SQLAlchemy ``Column`` declarations consistent with
``app/models/conversation.py`` for full Python 3.11-3.14 and
PostgreSQL/SQLite compatibility.
"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)

from app.core.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_uuid() -> str:
    return str(uuid4())


class Shipment(Base):
    """Tracked shipment state synchronized with verified TMS write-backs."""

    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "awb", name="uq_shipments_tenant_awb"),
        Index("ix_shipments_status_outcome", "ndr_status", "final_outcome"),
        Index("ix_shipments_reason", "ndr_reason"),
    )

    id = Column(String(36), primary_key=True, default=_new_uuid)
    tenant_id = Column(String(36), ForeignKey("tenants.id"), nullable=False, index=True)
    awb = Column(String(64), nullable=False, index=True)
    ndr_id = Column(String(64), default="", nullable=False)
    brand = Column(String(128), default="", nullable=False)
    city = Column(String(64), default="", nullable=False)

    ndr_reason = Column(String(64), nullable=False)
    ndr_status = Column(String(16), default="open", nullable=False)  # open | closed
    contact_status = Column(
        String(24), default="pending", nullable=False
    )  # pending | contacted | no_reply | opted_out
    conversation_id = Column(String(36), ForeignKey("conversations.id"), nullable=True, index=True)

    final_outcome = Column(String(40), nullable=True)
    reattempt_date = Column(String(10), nullable=True)  # YYYY-MM-DD (IST)
    reattempt_slot = Column(String(16), nullable=True)  # morning | afternoon | evening
    address_updated = Column(Boolean, default=False, nullable=False)
    address_pincode = Column(String(12), nullable=True)
    payment_mode = Column(String(32), default="COD", nullable=False)
    payment_link = Column(String(255), nullable=True)
    rto_status = Column(String(24), default="none", nullable=False)  # none | confirmed
    opted_out = Column(Boolean, default=False, nullable=False)
    tms_status = Column(String(40), default="NDR", nullable=False)

    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class ShipmentTimelineEvent(Base):
    """Append-only, PII-safe event timeline for each tracked shipment."""

    __tablename__ = "shipment_timeline"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_shipment_timeline_dedup_key"),
        Index("ix_shipment_timeline_shipment_at", "shipment_id", "occurred_at"),
        Index("ix_shipment_timeline_awb_at", "awb", "occurred_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(36), ForeignKey("tenants.id"), nullable=False)
    shipment_id = Column(String(36), ForeignKey("shipments.id"), nullable=False)
    awb = Column(String(64), nullable=False)
    conversation_id = Column(String(36), ForeignKey("conversations.id"), nullable=True)
    event_type = Column(String(48), nullable=False)
    dedup_key = Column(String(160), nullable=True)
    metadata_json = Column(JSON, default=dict, nullable=False)
    occurred_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
