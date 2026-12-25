"""FastAPI application factory for Dellivery NDR Rescue (M3 scope)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from fastapi import FastAPI

from app.api import eval as eval_api
from app.api import health as health_api
from app.api import shipments as shipments_api
from app.core.config import Settings, get_settings
from app.core.crypto import KeyVault
from app.core.db import create_db_engine, create_session_factory, init_db
from app.core.logging import configure_logging
from app.tms.client import TmsClient


def create_app(
    *,
    settings: Settings | None = None,
    tms_client_factory: Callable[[str], TmsClient] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application with persistent DB state."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    engine = create_db_engine(cfg.database_url)
    init_db(engine)
    session_factory = create_session_factory(engine)
    key_vault = KeyVault(cfg.app_encryption_key, app_env=cfg.app_env)

    application = FastAPI(
        title="Dellivery NDR Rescue",
        version="0.3.0",
        description="Multilingual NDR rescue conversation agent and evaluation API (M3).",
    )
    application.state.settings = cfg
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.key_vault = key_vault
    application.state.tms_client_factory = tms_client_factory or (
        lambda key: TmsClient(key, settings=cfg)
    )
    application.state.now_fn = now_fn

    application.include_router(health_api.router)
    application.include_router(eval_api.router)
    application.include_router(shipments_api.router)
    return application


app = create_app()
