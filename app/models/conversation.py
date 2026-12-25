"""Persistent database models for M3 conversation state and outcomes.

Uses portable SQLAlchemy ``Column`` declarations so models work cleanly across
Python 3.11-3.14 with SQLAlchemy 2.0.x on both PostgreSQL and SQLite.
"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from app.core.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_uuid() -> str:
    return str(uuid4())


class Tenant(Base):
    """Per-API-key tenant record storing only SHA-256 hash and encrypted key."""

    __tablename__ = "tenants"

    id = Column(String(36), primary_key=True, default=_new_uuid)
    tms_key_hash = Column(String(64), unique=True, index=True, nullable=False)
    tms_key_enc = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class Conversation(Base):
    """Persistent state for one NDR customer rescue conversation."""

    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("reminder_count >= 0 AND reminder_count <= 1", name="ck_max_one_reminder"),
        Index("ix_conversations_tenant_awb", "tenant_id", "awb"),
        Index("ix_conversations_stage", "stage"),
    )

    id = Column(String(36), primary_key=True, default=_new_uuid)
    tenant_id = Column(String(36), ForeignKey("tenants.id"), nullable=False)
    awb = Column(String(64), nullable=False, index=True)
    ndr_id = Column(String(64), default="", nullable=False)
    reason_code = Column(String(64), nullable=False)
    courier_remark = Column(String(255), default="", nullable=False)
    brand = Column(String(128), default="", nullable=False)
    payment_mode = Column(String(32), default="COD", nullable=False)
    cod_amount = Column(Integer, default=0, nullable=False)
    customer_name = Column(String(128), default="", nullable=False)
    preferred_language = Column(String(16), nullable=True)
    city = Column(String(64), default="", nullable=False)
    existing_address_json = Column(JSON, default=dict, nullable=False)

    language = Column(String(16), default="en", nullable=False)
    stage = Column(String(40), default="AWAITING_INITIAL_REPLY", nullable=False)
    collected_json = Column(JSON, default=dict, nullable=False)
    pending_action_json = Column(JSON, nullable=True)
    confirmation_status = Column(String(20), default="none", nullable=False)
    tms_result_json = Column(JSON, nullable=True)
    final_outcome = Column(String(40), nullable=True)
    reminder_count = Column(Integer, default=0, nullable=False)
    owner_mode = Column(String(16), default="bot", nullable=False)  # bot | human
    assigned_operator = Column(String(64), nullable=True)
    taken_over_at = Column(DateTime(timezone=True), nullable=True)

    last_inbound_text = Column(Text, nullable=True)
    last_outbound_json = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)
    closed_at = Column(DateTime(timezone=True), nullable=True)


class ConversationMessage(Base):
    """Ordered message log storing both raw display text and PII-redacted text."""

    __tablename__ = "conversation_messages"
    __table_args__ = (Index("ix_conv_messages_conv_created", "conversation_id", "created_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(36), ForeignKey("conversations.id"), nullable=False)
    direction = Column(String(16), nullable=False)  # inbound | outbound
    sender = Column(String(16), nullable=False)  # customer | bot | system
    body = Column(Text, nullable=False)
    body_redacted = Column(Text, nullable=False)
    language = Column(String(16), default="en", nullable=False)
    intent = Column(String(40), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class ConversationEvent(Base):
    """Append-only audit trail per conversation / shipment."""

    __tablename__ = "conversation_events"
    __table_args__ = (Index("ix_conv_events_awb_created", "awb", "created_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(36), ForeignKey("conversations.id"), nullable=False)
    awb = Column(String(64), nullable=False)
    event_type = Column(String(64), nullable=False)
    summary = Column(Text, nullable=False)
    metadata_json = Column(JSON, default=dict, nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class OptOutRecord(Base):
    """Permanent STOP opt-out registry scoped by tenant and AWB."""

    __tablename__ = "opt_outs"
    __table_args__ = (UniqueConstraint("tenant_id", "awb", name="uq_opt_out_tenant_awb"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(36), ForeignKey("tenants.id"), nullable=False)
    awb = Column(String(64), nullable=False)
    trigger_redacted = Column(Text, default="", nullable=False)
    tms_synced = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class ProcessedWrite(Base):
    """Outbox / duplicate-write protection record for TMS operations."""

    __tablename__ = "tms_writes"

    id = Column(String(36), primary_key=True, default=_new_uuid)
    tenant_id = Column(String(36), ForeignKey("tenants.id"), nullable=False)
    conversation_id = Column(String(36), ForeignKey("conversations.id"), nullable=False)
    awb = Column(String(64), nullable=False, index=True)
    action_type = Column(String(32), nullable=False)
    idempotency_key = Column(String(96), unique=True, nullable=False)
    payload_json = Column(JSON, default=dict, nullable=False)
    status = Column(String(24), default="pending", nullable=False)
    result_json = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)
