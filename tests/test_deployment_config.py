"""Tests for production deployment configuration and fail-closed guards."""

from __future__ import annotations

import pytest
from app.core.config import Settings
from app.core.crypto import KeyVault
from app.core.db import normalize_database_url
from app.main import create_app


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("postgres://user:pass@host:5432/db", "postgresql+psycopg://user:pass@host:5432/db"),
        ("postgresql://user:pass@host:5432/db", "postgresql+psycopg://user:pass@host:5432/db"),
        (
            "postgresql+psycopg://user:pass@host:5432/db",
            "postgresql+psycopg://user:pass@host:5432/db",
        ),
        ("sqlite:///./local.db", "sqlite:///./local.db"),
    ],
)
def test_normalize_database_url(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected


def test_production_rejects_sqlite_database() -> None:
    settings = Settings(
        app_env="production",
        database_url="sqlite:///./prod.db",
        app_encryption_key=KeyVault.generate_key(),
        ops_basic_auth_username="admin",
        ops_basic_auth_password="strong-password",
        ops_session_secret="strong-session-secret",
    )
    with pytest.raises(RuntimeError, match="SQLite is not permitted"):
        create_app(settings=settings)


def test_production_rejects_missing_encryption_key() -> None:
    with pytest.raises(RuntimeError, match="APP_ENCRYPTION_KEY"):
        KeyVault("", app_env="production")


def test_production_rejects_missing_ops_credentials() -> None:
    from app.core.security import OpsAuthManager

    with pytest.raises(RuntimeError, match="OPS_SESSION_SECRET"):
        OpsAuthManager(
            username="admin",
            password="pw",
            session_secret="",
            app_env="production",
        )
    with pytest.raises(RuntimeError, match="OPS_BASIC_AUTH_USERNAME"):
        OpsAuthManager(
            username="",
            password="",
            session_secret="valid-secret",
            app_env="production",
        )
