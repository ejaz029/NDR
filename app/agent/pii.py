"""PII masking helpers shared by the conversation agent before logging or LLM calls."""

from __future__ import annotations

import re

from app.core.logging import redact_text

_ADDRESS_HINT_RE = re.compile(
    r"(?i)\b(?:flat|house|plot|bldg|building|apt|apartments|lane|sector|cross|nagar|colony)\b[^.;\n]{0,80}"
)


def mask_pii(text: str, *, customer_name: str = "", mask_addresses: bool = False) -> str:
    """Mask phone numbers, tokens, optional names, and optional street addresses."""
    sanitized = redact_text(text)
    if customer_name and customer_name.strip():
        escaped = re.escape(customer_name.strip())
        sanitized = re.sub(rf"(?i)\b{escaped}\b", "[CUSTOMER_NAME]", sanitized)
    if mask_addresses:
        sanitized = _ADDRESS_HINT_RE.sub("[ADDRESS_REDACTED]", sanitized)
    return sanitized


def build_safe_llm_prompt(
    user_message: str,
    *,
    customer_name: str = "",
    system_instruction: str = "",
) -> dict[str, str]:
    """Construct a PII-masked prompt payload safe for external LLM APIs."""
    return {
        "system": redact_text(system_instruction),
        "user": mask_pii(user_message, customer_name=customer_name, mask_addresses=True),
    }
