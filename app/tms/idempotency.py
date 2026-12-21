"""Deterministic hashing and idempotency-key helpers for TMS writes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any


def hash_api_key(api_key: str) -> str:
    """Return a SHA-256 hex digest identifying an API key without exposing it."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def build_idempotency_key(
    api_key: str,
    awb: str,
    action_type: str,
    payload: Mapping[str, Any],
) -> str:
    """Build a stable, deterministic ``Idempotency-Key`` for a logical write.

    Retries of the same tenant + AWB + action + canonical payload always produce
    the exact same key, preventing double-booked re-attempts or duplicate writes.
    """
    tenant_digest = hash_api_key(api_key)[:16]
    canonical_payload = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    material = f"{tenant_digest}:{awb.strip()}:{action_type.strip()}:{canonical_payload}"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:40]
    return f"ndr-{action_type.strip().replace('_', '-')}-{digest}"
