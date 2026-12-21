"""Verified Pydantic schemas for the Dellivery TMS sandbox API.

Field names and response envelopes are derived strictly from the live TMS API
documentation and verified sandbox responses at
https://d2fx6o52qv8n2b.cloudfront.net.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DeliverySlot = Literal["morning", "afternoon", "evening"]
NdrStatusFilter = Literal["open", "closed"]


class TmsErrorDetail(BaseModel):
    """Inner error object returned by the TMS API."""

    model_config = ConfigDict(extra="ignore")

    code: str
    message: str


class TmsErrorBody(BaseModel):
    """Top-level error envelope: ``{"error": {"code", "message"}}``."""

    model_config = ConfigDict(extra="ignore")

    error: TmsErrorDetail


class TmsCustomer(BaseModel):
    """Customer object embedded in an NDR event."""

    model_config = ConfigDict(extra="ignore")

    name: str
    phone: str
    preferred_language: str | None = None


class TmsAddress(BaseModel):
    """Delivery address object returned on NDRs and shipments."""

    model_config = ConfigDict(extra="ignore")

    line1: str
    landmark: str | None = None
    city: str
    pincode: str


class TmsItem(BaseModel):
    """Line item in an NDR event."""

    model_config = ConfigDict(extra="ignore")

    sku: str
    name: str
    qty: int = Field(ge=1)


class TmsNdrEvent(BaseModel):
    """Single NDR event returned by ``GET /v1/ndr`` and ``POST /v1/sandbox/ndr``."""

    model_config = ConfigDict(extra="ignore")

    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str
    attempt_no: int = Field(ge=1)
    attempted_at: datetime
    payment_mode: str
    cod_amount: int = Field(ge=0)
    customer: TmsCustomer
    address: TmsAddress
    items: list[TmsItem] = Field(default_factory=list)


class TmsNdrPage(BaseModel):
    """Paginated NDR list envelope returned by ``GET /v1/ndr``."""

    model_config = ConfigDict(extra="ignore")

    data: list[TmsNdrEvent] = Field(default_factory=list)
    page: int | None = None
    per_page: int | None = None
    total: int | None = None
    next_page: int | None = None


class TmsNextAttempt(BaseModel):
    """Scheduled re-attempt date and slot on a shipment."""

    model_config = ConfigDict(extra="ignore")

    date: date
    slot: DeliverySlot


class TmsTimelineEvent(BaseModel):
    """Single timeline entry on ``GET /v1/shipments/{awb}``."""

    model_config = ConfigDict(extra="ignore")

    at: datetime
    event: str
    detail: str = ""


class TmsShipment(BaseModel):
    """Shipment snapshot returned by ``GET /v1/shipments/{awb}``."""

    model_config = ConfigDict(extra="ignore")

    awb: str
    brand: str
    status: str
    payment_mode: str
    cod_amount: int = Field(ge=0)
    address: TmsAddress
    next_attempt: TmsNextAttempt | None = None
    opted_out: bool = False
    payment_link: str | None = None
    timeline: list[TmsTimelineEvent] = Field(default_factory=list)


class TmsWriteResponse(BaseModel):
    """Response snapshot returned by shipment write POST endpoints."""

    model_config = ConfigDict(extra="ignore")

    awb: str
    status: str
    next_attempt: TmsNextAttempt | None = None
    address: TmsAddress
    payment_mode: str
    payment_link: str | None = None
    opted_out: bool = False


class TmsPincodeStatus(BaseModel):
    """Serviceability response returned by ``GET /v1/pincodes/{pincode}``."""

    model_config = ConfigDict(extra="ignore")

    pincode: str
    valid: bool
    serviceable: bool


class TmsSandboxTenantResponse(BaseModel):
    """Response returned by ``POST /v1/sandbox/tenants``."""

    model_config = ConfigDict(extra="ignore")

    tenant_id: str
    api_key: str
    ndr_events: int


class ReattemptRequest(BaseModel):
    """Payload for ``POST /v1/shipments/{awb}/reattempt``."""

    date: str
    slot: DeliverySlot
    note: str = ""


class AddressUpdateRequest(BaseModel):
    """Payload for ``POST /v1/shipments/{awb}/address``."""

    line1: str = Field(min_length=1)
    landmark: str = Field(default="")
    city: str = Field(min_length=1)
    pincode: str = Field(min_length=6, max_length=6)


class PaymentModeRequest(BaseModel):
    """Payload for ``POST /v1/shipments/{awb}/payment-mode``."""

    mode: Literal["prepaid"] = "prepaid"


class RtoRequest(BaseModel):
    """Payload for ``POST /v1/shipments/{awb}/rto``."""

    reason: str = Field(min_length=1)


class WebhookRegisterRequest(BaseModel):
    """Payload for ``POST /v1/webhooks``."""

    url: str = Field(min_length=1)


class SandboxNdrRequest(BaseModel):
    """Payload for ``POST /v1/sandbox/ndr``."""

    reason_code: str = Field(min_length=1)
    language: str | None = None
    customer_name: str | None = None
