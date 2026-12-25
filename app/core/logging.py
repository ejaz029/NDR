"""Structured JSON logging with automatic PII and API-key redaction."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]+")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{9}(?!\d)")
_API_KEY_KV_RE = re.compile(
    r"(?i)(api[_\-]?key|tms[_\-]?api[_\-]?key|authorization|token)\s*[:=]\s*['\"]?(?!Bearer\b)([^\s'\",}]+)"
)
_REDACTED_KEYS = frozenset(
    {
        "api_key",
        "tms_api_key",
        "authorization",
        "token",
        "secret",
        "password",
        "ops_basic_auth_password",
        "ops_session_secret",
        "csrf_token",
        "payment_link",
        "phone",
        "customer_phone",
        "customer_name",
        "name",
        "line1",
        "landmark",
        "address",
        "address_line1",
        "address_landmark",
        "full_address",
        "customer_address",
        "street",
    }
)


def redact_text(value: str) -> str:
    """Redact Bearer tokens, API key pairs, and 10-digit Indian phone numbers from text."""
    redacted = _BEARER_RE.sub("Bearer [REDACTED]", value)
    redacted = _API_KEY_KV_RE.sub(r"\1=[REDACTED]", redacted)
    return _PHONE_RE.sub("[PHONE_REDACTED]", redacted)


def redact_value(value: Any, *, key: str | None = None) -> Any:
    """Recursively sanitize nested mappings/sequences before logging."""
    if key is not None and key.lower() in _REDACTED_KEYS:
        return "[REDACTED]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {str(k): redact_value(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    return value


class JsonRedactingFormatter(logging.Formatter):
    """Format log records as single-line JSON with PII and secret redaction."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        extra_fields = getattr(record, "structured_fields", None)
        if isinstance(extra_fields, Mapping):
            payload.update(redact_value(extra_fields))
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


class PIIRedactionFilter(logging.Filter):
    """Ensure even standard formatters never emit raw tokens or phone numbers."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage())
        record.args = ()
        return True


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging with JSON formatting and PII/secret redaction."""
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler()
    handler.setFormatter(JsonRedactingFormatter())
    handler.addFilter(PIIRedactionFilter())
    root.handlers = [handler]


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    **fields: Any,
) -> None:
    """Emit a structured, redacted log event."""
    logger.log(
        level,
        event,
        extra={"structured_fields": {"event": event, **fields}},
    )
