"""Exact Pydantic request/response schemas for challenge evaluation endpoints."""

from __future__ import annotations

from pydantic import BaseModel, Field


class EvalMessageOut(BaseModel):
    """Single message object returned by evaluator endpoints."""

    text: str


class EvalStartRequest(BaseModel):
    """Request body for ``POST /api/eval/conversations``."""

    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1)


class EvalStartResponse(BaseModel):
    """Response body for ``POST /api/eval/conversations``."""

    conversation_id: str
    messages: list[EvalMessageOut]


class EvalMessageRequest(BaseModel):
    """Request body for ``POST /api/eval/conversations/{id}/messages``."""

    text: str


class EvalMessageResponse(BaseModel):
    """Response body for ``POST /api/eval/conversations/{id}/messages``."""

    messages: list[EvalMessageOut]
