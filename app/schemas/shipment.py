"""Pydantic response schemas for M4 shipment tracking and timeline APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ShipmentTimelineEventOut(BaseModel):
    """Single append-only event on a shipment timeline."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    awb: str
    conversation_id: str | None = None
    event_type: str
    metadata_json: dict[str, Any]
    occurred_at: datetime
    created_at: datetime


class ShipmentSummaryOut(BaseModel):
    """Tracked shipment record returned in list and detail endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    awb: str
    ndr_id: str
    brand: str
    city: str
    ndr_reason: str
    ndr_status: str
    contact_status: str
    conversation_id: str | None = None
    final_outcome: str | None = None
    reattempt_date: str | None = None
    reattempt_slot: str | None = None
    address_updated: bool
    address_pincode: str | None = None
    payment_mode: str
    payment_link: str | None = None
    rto_status: str
    opted_out: bool
    tms_status: str
    last_synced_at: datetime | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ShipmentDetailOut(ShipmentSummaryOut):
    """Shipment record paired with its ordered append-only timeline."""

    timeline: list[ShipmentTimelineEventOut]


class ShipmentListOut(BaseModel):
    """Paginated/filtered list of tracked shipments."""

    total: int
    items: list[ShipmentSummaryOut]


class ConversationMessageOut(BaseModel):
    """Safe conversation message representation (uses PII-redacted text option)."""

    id: int
    direction: str
    sender: str
    body: str
    language: str
    intent: str | None = None
    created_at: datetime


class ShipmentConversationOut(BaseModel):
    """Conversation metadata and ordered messages linked to a shipment."""

    conversation_id: str
    awb: str
    reason_code: str
    language: str
    stage: str
    confirmation_status: str
    final_outcome: str | None = None
    reminder_count: int
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None = None
    messages: list[ConversationMessageOut]


class ShipmentConversationsResponse(BaseModel):
    """Response body for ``GET /api/shipments/{awb}/conversations``."""

    awb: str
    conversations: list[ShipmentConversationOut]
