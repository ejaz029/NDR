"""SQLAlchemy 2.x database engine, base metadata, and session management."""

from __future__ import annotations

import logging
from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def normalize_database_url(database_url: str) -> str:
    """Normalize provider-supplied Postgres URLs to use the ``psycopg`` v3 driver."""
    url = database_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine compatible with PostgreSQL and SQLite."""
    normalized = normalize_database_url(database_url)
    kwargs: dict[str, Any] = {"future": True}
    if normalized.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if normalized in {"sqlite://", "sqlite:///:memory:"}:
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_pre_ping"] = True
    return create_engine(normalized, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a configured sessionmaker bound to ``engine``."""
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    """Create all declared tables if they do not already exist."""
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)


def yield_session(factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Yield a database session and guarantee clean close."""
    session = factory()
    try:
        yield session
    finally:
        session.close()
