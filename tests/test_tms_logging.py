"""Unit tests for PII and API-key redaction in structured logs."""

from __future__ import annotations

import json
import logging

from app.core.logging import JsonRedactingFormatter, redact_text, redact_value


def test_redact_text_masks_tokens_and_phones() -> None:
    raw = "Authorization: Bearer super_secret_token_123 api_key=abcXYZ customer 9876543210"
    sanitized = redact_text(raw)
    assert "super_secret_token_123" not in sanitized
    assert "abcXYZ" not in sanitized
    assert "9876543210" not in sanitized
    assert "Bearer [REDACTED]" in sanitized
    assert "[PHONE_REDACTED]" in sanitized


def test_redact_value_masks_sensitive_nested_keys() -> None:
    data = {
        "awb": "DLV123456",
        "api_key": "secret-key",
        "customer": {"name": "Test User", "phone": "9123456789"},
        "address": {"line1": "Flat 101", "landmark": "Temple", "pincode": "400021"},
    }
    clean = redact_value(data)
    assert clean["awb"] == "DLV123456"
    assert clean["api_key"] == "[REDACTED]"
    assert clean["customer"] == "[REDACTED]" or clean["customer"]["phone"] == "[REDACTED]"
    assert clean["address"] == "[REDACTED]"


def test_json_formatter_outputs_redacted_json() -> None:
    formatter = JsonRedactingFormatter()
    record = logging.LogRecord(
        name="app.tms.client",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Failed for Bearer my_real_key_999 phone 9988776655",
        args=(),
        exc_info=None,
    )
    record.structured_fields = {"event": "tms_test", "api_key": "raw-secret", "awb": "DLV1"}
    parsed = json.loads(formatter.format(record))
    assert parsed["event"] == "tms_test"
    assert parsed["awb"] == "DLV1"
    assert parsed["api_key"] == "[REDACTED]"
    assert "my_real_key_999" not in parsed["message"]
    assert "9988776655" not in parsed["message"]
