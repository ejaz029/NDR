"""Application settings loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application configuration backed by environment variables / `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: str = "development"
    app_debug: bool = False
    app_timezone: str = "Asia/Kolkata"
    log_level: str = "INFO"
    app_encryption_key: str = ""
    database_url: str = "sqlite:///./ndr_rescue.db"
    reminder_delay_minutes: int = Field(default=30, ge=1)
    max_reminders: int = Field(default=1, ge=1, le=1)

    ops_basic_auth_username: str = ""
    ops_basic_auth_password: str = ""
    ops_session_secret: str = ""
    ops_session_ttl_seconds: int = Field(default=28800, ge=60)
    ops_cookie_secure: bool = False
    ops_reviewer_username: str = ""
    ops_reviewer_password: str = ""
    ops_reviewer_session_ttl_seconds: int = Field(default=7200, ge=60, le=86400)
    ops_reviewer_demo_enabled: bool = True
    channel_cost_per_msg_inr: float = Field(default=0.15, ge=0.0)

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_rate_limit_per_min: int = Field(default=28, ge=1, le=30)
    tms_max_retry_attempts: int = Field(default=5, ge=1, le=10)
    tms_request_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    tms_retry_base_delay_seconds: float = Field(default=0.5, gt=0.0, le=30.0)
    tms_retry_max_delay_seconds: float = Field(default=10.0, gt=0.0, le=120.0)
    tms_pincode_cache_ttl_seconds: float = Field(default=3600.0, ge=0.0)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
