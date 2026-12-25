"""Health check endpoint verifying application and database readiness."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz(request: Request) -> dict[str, str]:
    """Return service health after checking database connectivity."""
    factory = request.app.state.session_factory
    try:
        with factory() as session:
            session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("healthz_database_unavailable")
        raise HTTPException(status_code=503, detail="Database unavailable.") from None
    return {"status": "ok"}
