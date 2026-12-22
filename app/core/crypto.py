"""Symmetric encryption helper for sensitive per-tenant API keys at rest."""

from __future__ import annotations

import logging

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)


class KeyVault:
    """Encrypts and decrypts evaluator TMS API keys stored in the database.

    In production, ``APP_ENCRYPTION_KEY`` must be explicitly configured as a
    valid Fernet base64 key. In development/test, if unset, an ephemeral key is
    generated with a warning so keys are never hardcoded in source control.
    """

    def __init__(self, key: str = "", *, app_env: str = "development") -> None:
        cleaned = key.strip()
        if cleaned:
            self._fernet = Fernet(cleaned.encode("utf-8"))
        elif app_env.lower() == "production":
            raise RuntimeError(
                "APP_ENCRYPTION_KEY is required in production to protect persisted API keys."
            )
        else:
            logger.warning(
                "APP_ENCRYPTION_KEY is not set; using an ephemeral dev key. "
                "Persisted API keys will not decrypt across process restarts."
            )
            self._fernet = Fernet(Fernet.generate_key())

    @staticmethod
    def generate_key() -> str:
        """Generate a new URL-safe base64-encoded Fernet key."""
        return Fernet.generate_key().decode("utf-8")

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a secret string into a Fernet token string."""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, token: str) -> str:
        """Decrypt a Fernet token string back into the original secret."""
        try:
            return self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise RuntimeError("Failed to decrypt persisted TMS API key.") from exc
