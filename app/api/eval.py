"""Exact evaluation endpoints matching the challenge specification.

Endpoints:
- ``POST /api/eval/conversations``
- ``POST /api/eval/conversations/{id}/messages``
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.agent.orchestrator import ConversationOrchestrator
from app.schemas.eval import (
    EvalMessageOut,
    EvalMessageRequest,
    EvalMessageResponse,
    EvalStartRequest,
    EvalStartResponse,
)
from app.services.state_manager import StateManager
from app.tms.exceptions import (
    TmsAuthError,
    TmsError,
    TmsNotFoundError,
    TmsRateLimitError,
    TmsValidationError,
)

router = APIRouter(prefix="/api/eval", tags=["eval"])


def _get_db(request: Request):
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


def _build_orchestrator(request: Request, session: Session) -> ConversationOrchestrator:
    state = StateManager(session, request.app.state.key_vault)
    return ConversationOrchestrator(
        state,
        tms_client_factory=request.app.state.tms_client_factory,
        now_fn=request.app.state.now_fn,
    )


def _map_tms_error(exc: TmsError) -> HTTPException:
    if isinstance(exc, TmsAuthError):
        return HTTPException(status_code=401, detail=str(exc))
    if isinstance(exc, TmsNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, TmsValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, TmsRateLimitError):
        return HTTPException(status_code=429, detail=str(exc))
    return HTTPException(status_code=502, detail=str(exc))


@router.post("/conversations", response_model=EvalStartResponse)
def start_eval_conversation(
    payload: EvalStartRequest,
    request: Request,
    session: Session = Depends(_get_db),  # noqa: B008
) -> EvalStartResponse:
    """Retrieve the shipment's NDR from TMS and start the tailored conversation."""
    orchestrator = _build_orchestrator(request, session)
    try:
        conversation_id, replies = orchestrator.start_conversation(
            awb=payload.awb,
            tms_api_key=payload.tms_api_key,
        )
    except TmsError as exc:
        session.rollback()
        raise _map_tms_error(exc) from exc
    return EvalStartResponse(
        conversation_id=conversation_id,
        messages=[EvalMessageOut(text=text) for text in replies],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=EvalMessageResponse)
def post_eval_message(
    conversation_id: str,
    payload: EvalMessageRequest,
    request: Request,
    session: Session = Depends(_get_db),  # noqa: B008
) -> EvalMessageResponse:
    """Process one customer message, execute confirmed TMS write-back, return replies."""
    orchestrator = _build_orchestrator(request, session)
    try:
        replies = orchestrator.handle_message(
            conversation_id=conversation_id,
            text=payload.text,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TmsError as exc:
        session.rollback()
        raise _map_tms_error(exc) from exc
    return EvalMessageResponse(
        messages=[EvalMessageOut(text=text) for text in replies],
    )
