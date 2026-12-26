"""FastAPI application factory for Dellivery NDR Rescue (M3 scope)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api import eval as eval_api
from app.api import health as health_api
from app.api import shipments as shipments_api
from app.core.config import Settings, get_settings
from app.core.crypto import KeyVault
from app.core.db import create_db_engine, create_session_factory, init_db
from app.core.logging import configure_logging
from app.core.security import OpsAuthManager
from app.tms.client import TmsClient
from app.web import ops as ops_web

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(
    *,
    settings: Settings | None = None,
    tms_client_factory: Callable[[str], TmsClient] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application with persistent DB state."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    if cfg.app_env.lower() == "production" and cfg.database_url.strip().startswith("sqlite"):
        raise RuntimeError(
            "SQLite is not permitted in production. Set DATABASE_URL to a PostgreSQL instance."
        )

    engine = create_db_engine(cfg.database_url)
    init_db(engine)
    session_factory = create_session_factory(engine)
    key_vault = KeyVault(cfg.app_encryption_key, app_env=cfg.app_env)
    ops_auth = OpsAuthManager(
        username=cfg.ops_basic_auth_username,
        password=cfg.ops_basic_auth_password,
        session_secret=cfg.ops_session_secret,
        ttl_seconds=cfg.ops_session_ttl_seconds,
        cookie_secure=cfg.ops_cookie_secure,
        app_env=cfg.app_env,
        reviewer_username=cfg.ops_reviewer_username,
        reviewer_password=cfg.ops_reviewer_password,
        reviewer_ttl_seconds=cfg.ops_reviewer_session_ttl_seconds,
        reviewer_demo_enabled=cfg.ops_reviewer_demo_enabled,
    )

    application = FastAPI(
        title="Dellivery NDR Rescue",
        version="0.5.0",
        description="Multilingual NDR rescue agent, TMS tracking, and Operations Console (M5).",
    )
    application.state.settings = cfg
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.key_vault = key_vault
    application.state.ops_auth = ops_auth
    application.state.tms_client_factory = tms_client_factory or (
        lambda key: TmsClient(key, settings=cfg)
    )
    application.state.now_fn = now_fn

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    application.include_router(health_api.router)
    application.include_router(eval_api.router)
    application.include_router(shipments_api.router)
    application.include_router(ops_web.router)
    return application


app = create_app()
