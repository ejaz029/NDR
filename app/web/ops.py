"""Jinja2 + HTMX Operations Console routes (M5).

Reuses existing services (``ShipmentTracker``, ``StateManager``, ``TakeoverService``,
``compute_dashboard_metrics``) and enforces authentication + CSRF on all mutations.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import (
    ROLE_REVIEWER,
    SESSION_COOKIE_NAME,
    OpsUser,
    authenticate_request,
    get_auth_manager,
    require_csrf,
)
from app.models.conversation import Conversation
from app.services.metrics import compute_dashboard_metrics
from app.services.shipment_tracker import ShipmentTracker
from app.services.state_manager import StateManager
from app.services.takeover import TakeoverService
from app.tms.exceptions import TmsError

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["ops"])

NDR_REASONS = (
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
)
OUTCOMES = (
    "REATTEMPT_SCHEDULED",
    "ADDRESS_UPDATED",
    "PREPAID_PENDING",
    "RTO_CONFIRMED",
    "OPTED_OUT",
    "NO_REPLY",
    "CLOSED_POLITELY",
    "NEEDS_HUMAN_REVIEW",
)


def _outcome_badge_class(value: str | None) -> str:
    if value in {"REATTEMPT_SCHEDULED", "ADDRESS_UPDATED", "PREPAID_PENDING"}:
        return "badge-success"
    if value in {"NEEDS_HUMAN_REVIEW", "NO_REPLY"}:
        return "badge-warn"
    if value in {"RTO_CONFIRMED", "OPTED_OUT"}:
        return "badge-danger"
    if value == "CLOSED_POLITELY":
        return "badge-neutral"
    return "badge-info"


def _status_badge_class(value: str | None) -> str:
    if value == "closed":
        return "badge-success"
    return "badge-warn"


templates.env.filters["outcome_badge"] = _outcome_badge_class
templates.env.filters["status_badge"] = _status_badge_class


def _get_db(request: Request):
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


def _redirect_login() -> RedirectResponse:
    return RedirectResponse(url="/ops/login", status_code=303)


def _require_page_user(request: Request) -> OpsUser | RedirectResponse:
    user = authenticate_request(request)
    if user is None:
        return _redirect_login()
    return user


def _require_operator_page_user(request: Request) -> OpsUser | RedirectResponse:
    user = _require_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    if not user.is_operator:
        raise HTTPException(
            status_code=403,
            detail="Read-only reviewer demo account cannot perform write operations.",
        )
    return user


def _build_shipment_table_context(
    session: Session,
    *,
    search: str | None,
    reason: str | None,
    status: str | None,
    outcome: str | None,
    page: int,
    per_page: int,
) -> dict[str, Any]:
    tracker = ShipmentTracker(session)
    clean_search = search.strip() if search else None
    clean_reason = reason.strip() if reason else None
    clean_status = status.strip() if status else None
    clean_outcome = outcome.strip() if outcome else None

    total = tracker.count_shipments(
        search=clean_search,
        ndr_reason=clean_reason,
        ndr_status=clean_status,
        final_outcome=clean_outcome,
    )
    total_pages = max(1, math.ceil(total / per_page))
    safe_page = min(max(1, page), total_pages)
    offset = (safe_page - 1) * per_page
    shipments = tracker.list_shipments(
        search=clean_search,
        ndr_reason=clean_reason,
        ndr_status=clean_status,
        final_outcome=clean_outcome,
        limit=per_page,
        offset=offset,
    )

    conv_ids = [s.conversation_id for s in shipments if s.conversation_id]
    owner_map: dict[str, str] = {}
    if conv_ids:
        rows = session.execute(
            select(Conversation.id, Conversation.owner_mode).where(Conversation.id.in_(conv_ids))
        ).all()
        owner_map = {str(cid): str(mode) for cid, mode in rows}

    def _page_url(target_page: int) -> str:
        params: dict[str, str | int] = {"page": target_page, "per_page": per_page}
        if clean_search:
            params["search"] = clean_search
        if clean_reason:
            params["reason"] = clean_reason
        if clean_status:
            params["status"] = clean_status
        if clean_outcome:
            params["outcome"] = clean_outcome
        return f"/ops/shipments?{urlencode(params)}"

    return {
        "shipments": shipments,
        "owner_map": owner_map,
        "total": total,
        "page": safe_page,
        "per_page": per_page,
        "total_pages": total_pages,
        "prev_url": _page_url(safe_page - 1) if safe_page > 1 else None,
        "next_url": _page_url(safe_page + 1) if safe_page < total_pages else None,
        "search": clean_search or "",
        "reason": clean_reason or "",
        "status": clean_status or "",
        "outcome": clean_outcome or "",
        "ndr_reasons": NDR_REASONS,
        "outcomes": OUTCOMES,
    }


def _load_detail_context(
    request: Request,
    session: Session,
    user: OpsUser,
    awb: str,
    *,
    flash: str = "",
    error: str = "",
) -> dict[str, Any]:
    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail=f"Shipment '{awb}' not found.")

    state = StateManager(session, request.app.state.key_vault)
    conversation: Conversation | None = None
    messages = []
    if shipment.conversation_id:
        conversation = state.get_conversation(shipment.conversation_id)
        if conversation is not None:
            messages = state.list_messages(conversation.id)

    display_messages = [
        {
            "sender": m.sender,
            "language": m.language,
            "created_at": m.created_at,
            "body_redacted": (
                re.sub(r"https?://\S+", "[LINK_HIDDEN_IN_DEMO]", m.body_redacted)
                if user.is_reviewer
                else m.body_redacted
            ),
        }
        for m in messages
    ]

    timeline = tracker.get_timeline(shipment.id)
    return {
        "request": request,
        "user": user,
        "active_nav": "shipments",
        "shipment": shipment,
        "conversation": conversation,
        "messages": display_messages,
        "timeline": timeline,
        "flash": flash,
        "error": error,
    }


# ------------------------------------------------------------------
# Root redirect & Authentication
# ------------------------------------------------------------------


@router.get("/", include_in_schema=False)
def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/ops", status_code=303)


@router.get("/ops/login", response_class=HTMLResponse)
def login_page(request: Request) -> Response:
    if authenticate_request(request) is not None:
        return RedirectResponse(url="/ops", status_code=303)
    auth = get_auth_manager(request)
    return templates.TemplateResponse(
        request,
        "ops/login.html",
        {
            "request": request,
            "error": ""
            if auth.is_configured or auth.is_demo_login_enabled
            else "Operator credentials are not configured in environment variables.",
            "demo_enabled": auth.is_demo_login_enabled,
            "demo_username": auth.reviewer_username if auth.is_demo_login_enabled else "",
        },
    )


@router.post("/ops/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
) -> Response:
    auth = get_auth_manager(request)
    role = auth.authenticate_credentials(username, password)
    if role is None:
        return templates.TemplateResponse(
            request,
            "ops/login.html",
            {
                "request": request,
                "error": "Invalid username or password.",
                "demo_enabled": auth.is_demo_login_enabled,
                "demo_username": auth.reviewer_username if auth.is_demo_login_enabled else "",
            },
            status_code=401,
        )
    token, _ = auth.create_session_token(username.strip(), role=role)
    resp = RedirectResponse(url="/ops", status_code=303)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=auth.session_ttl_for_role(role),
        httponly=True,
        samesite="lax",
        secure=auth.cookie_secure,
        path="/",
    )
    return resp


@router.post("/ops/demo-login")
def demo_login_submit(request: Request) -> RedirectResponse:
    """Start a dedicated read-only reviewer session without exposing passwords."""
    auth = get_auth_manager(request)
    if not auth.is_demo_login_enabled:
        raise HTTPException(status_code=403, detail="Reviewer demo access is disabled.")
    token, _ = auth.create_session_token(auth.reviewer_username, role=ROLE_REVIEWER)
    resp = RedirectResponse(url="/ops", status_code=303)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=auth.session_ttl_for_role(ROLE_REVIEWER),
        httponly=True,
        samesite="lax",
        secure=auth.cookie_secure,
        path="/",
    )
    return resp


@router.post("/ops/logout")
def logout_submit(
    request: Request,
    csrf_token: str = Form(""),
) -> RedirectResponse:
    user = authenticate_request(request)
    if user is not None:
        require_csrf(request, user, csrf_token)
    resp = RedirectResponse(url="/ops/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return resp


# ------------------------------------------------------------------
# Dashboard & Metrics Partial
# ------------------------------------------------------------------


@router.get("/ops", response_class=HTMLResponse)
def ops_dashboard(
    request: Request,
    session: Session = Depends(_get_db),  # noqa: B008
) -> Response:
    user = _require_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    metrics = compute_dashboard_metrics(session)
    return templates.TemplateResponse(
        request,
        "ops/dashboard.html",
        {
            "request": request,
            "user": user,
            "active_nav": "dashboard",
            "metrics": metrics,
        },
    )


@router.get("/ops/partials/metrics", response_class=HTMLResponse)
def ops_metrics_partial(
    request: Request,
    session: Session = Depends(_get_db),  # noqa: B008
) -> Response:
    user = authenticate_request(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    metrics = compute_dashboard_metrics(session)
    return templates.TemplateResponse(
        request,
        "ops/partials/metrics_panel.html",
        {"request": request, "metrics": metrics},
    )


# ------------------------------------------------------------------
# Shipment Management & Table Partial
# ------------------------------------------------------------------


@router.get("/ops/shipments", response_class=HTMLResponse)
def ops_shipments_page(
    request: Request,
    search: str | None = Query(default=None),
    reason: str | None = Query(default=None),
    status: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(_get_db),  # noqa: B008
) -> Response:
    user = _require_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    ctx = _build_shipment_table_context(
        session,
        search=search,
        reason=reason,
        status=status,
        outcome=outcome,
        page=page,
        per_page=per_page,
    )
    return templates.TemplateResponse(
        request,
        "ops/shipments.html",
        {"request": request, "user": user, "active_nav": "shipments", **ctx},
    )


@router.get("/ops/partials/shipments", response_class=HTMLResponse)
def ops_shipments_partial(
    request: Request,
    search: str | None = Query(default=None),
    reason: str | None = Query(default=None),
    status: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(_get_db),  # noqa: B008
) -> Response:
    user = authenticate_request(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    ctx = _build_shipment_table_context(
        session,
        search=search,
        reason=reason,
        status=status,
        outcome=outcome,
        page=page,
        per_page=per_page,
    )
    return templates.TemplateResponse(
        request,
        "ops/partials/shipments_table.html",
        {"request": request, **ctx},
    )


# ------------------------------------------------------------------
# Shipment Detail & Human Takeover Workflow
# ------------------------------------------------------------------


@router.get("/ops/shipments/{awb}", response_class=HTMLResponse)
def ops_shipment_detail(
    awb: str,
    request: Request,
    flash: str = Query(default=""),
    error: str = Query(default=""),
    session: Session = Depends(_get_db),  # noqa: B008
) -> Response:
    user = _require_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    ctx = _load_detail_context(request, session, user, awb, flash=flash, error=error)
    return templates.TemplateResponse(request, "ops/shipment_detail.html", ctx)


@router.post("/ops/shipments/{awb}/flag-review")
def ops_flag_review(
    awb: str,
    request: Request,
    csrf_token: str = Form(""),
    note: str = Form(""),
    session: Session = Depends(_get_db),  # noqa: B008
) -> RedirectResponse:
    user = _require_operator_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    require_csrf(request, user, csrf_token)

    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail=f"Shipment '{awb}' not found.")
    state = StateManager(session, request.app.state.key_vault)
    conv = state.get_conversation(shipment.conversation_id) if shipment.conversation_id else None
    TakeoverService(session, state).flag_for_review(
        shipment=shipment, conversation=conv, operator=user.username, note=note
    )
    return RedirectResponse(
        url=f"/ops/shipments/{awb}?flash=Flagged+for+human+review",
        status_code=303,
    )


@router.post("/ops/shipments/{awb}/takeover")
def ops_takeover(
    awb: str,
    request: Request,
    csrf_token: str = Form(""),
    session: Session = Depends(_get_db),  # noqa: B008
) -> RedirectResponse:
    user = _require_operator_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    require_csrf(request, user, csrf_token)

    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb)
    if shipment is None or not shipment.conversation_id:
        raise HTTPException(status_code=404, detail="Linked conversation not found.")
    state = StateManager(session, request.app.state.key_vault)
    conv = state.get_conversation(shipment.conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Linked conversation not found.")
    TakeoverService(session, state).take_over(
        shipment=shipment, conversation=conv, operator=user.username
    )
    return RedirectResponse(
        url=f"/ops/shipments/{awb}?flash=Conversation+taken+over.+Automated+agent+paused.",
        status_code=303,
    )


@router.post("/ops/shipments/{awb}/reply")
def ops_operator_reply(
    awb: str,
    request: Request,
    csrf_token: str = Form(""),
    message: str = Form(""),
    session: Session = Depends(_get_db),  # noqa: B008
) -> RedirectResponse:
    user = _require_operator_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    require_csrf(request, user, csrf_token)

    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb)
    if shipment is None or not shipment.conversation_id:
        raise HTTPException(status_code=404, detail="Linked conversation not found.")
    state = StateManager(session, request.app.state.key_vault)
    conv = state.get_conversation(shipment.conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Linked conversation not found.")
    try:
        TakeoverService(session, state).send_operator_reply(
            shipment=shipment,
            conversation=conv,
            operator=user.username,
            text=message,
        )
    except (ValueError, PermissionError) as exc:
        return RedirectResponse(
            url=f"/ops/shipments/{awb}?{urlencode({'error': str(exc)})}",
            status_code=303,
        )
    return RedirectResponse(
        url=f"/ops/shipments/{awb}?flash=Operator+reply+recorded.",
        status_code=303,
    )


@router.post("/ops/shipments/{awb}/release")
def ops_release(
    awb: str,
    request: Request,
    csrf_token: str = Form(""),
    session: Session = Depends(_get_db),  # noqa: B008
) -> RedirectResponse:
    user = _require_operator_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    require_csrf(request, user, csrf_token)

    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb)
    if shipment is None or not shipment.conversation_id:
        raise HTTPException(status_code=404, detail="Linked conversation not found.")
    state = StateManager(session, request.app.state.key_vault)
    conv = state.get_conversation(shipment.conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Linked conversation not found.")
    TakeoverService(session, state).release_to_agent(
        shipment=shipment, conversation=conv, operator=user.username
    )
    return RedirectResponse(
        url=f"/ops/shipments/{awb}?flash=Released+back+to+automated+agent.",
        status_code=303,
    )


@router.post("/ops/shipments/{awb}/sync")
def ops_sync_shipment(
    awb: str,
    request: Request,
    csrf_token: str = Form(""),
    session: Session = Depends(_get_db),  # noqa: B008
) -> RedirectResponse:
    user = _require_operator_page_user(request)
    if isinstance(user, RedirectResponse):
        return user
    require_csrf(request, user, csrf_token)

    tracker = ShipmentTracker(session)
    shipment = tracker.get_shipment(awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail=f"Shipment '{awb}' not found.")
    state = StateManager(session, request.app.state.key_vault)
    api_key = state.get_tenant_api_key(shipment.tenant_id)
    try:
        with request.app.state.tms_client_factory(api_key) as client:
            tracker.sync_from_tms(shipment=shipment, tms_client=client)
        session.commit()
    except TmsError as exc:
        session.rollback()
        return RedirectResponse(
            url=f"/ops/shipments/{awb}?{urlencode({'error': f'TMS sync failed: {exc}'})}",
            status_code=303,
        )
    return RedirectResponse(
        url=f"/ops/shipments/{awb}?flash=Synced+with+TMS+successfully.",
        status_code=303,
    )
