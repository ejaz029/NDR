"""Authentication, role-based access, signed sessions, and CSRF protection.

Roles:
- ``operator``: full Operations Console and ``/api/shipments/*`` permissions.
- ``reviewer``: strictly read-only demo access (all mutations return HTTP 403).

Supports:
- Signed ``HttpOnly; SameSite=Lax`` session cookies for browser users.
- HTTP Basic Auth for API callers (``/api/shipments/*``).
- Per-session CSRF tokens verified with ``hmac.compare_digest`` on all Ops POSTs.
- Fail-closed behavior: protected routes reject unauthenticated access with 401/303.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "ndr_ops_session"
ROLE_OPERATOR = "operator"
ROLE_REVIEWER = "reviewer"
VALID_ROLES = frozenset({ROLE_OPERATOR, ROLE_REVIEWER})


@dataclass(slots=True)
class OpsUser:
    """Authenticated operator or read-only reviewer identity."""

    username: str
    role: str = ROLE_OPERATOR
    csrf_token: str = ""
    auth_method: str = "session"

    @property
    def is_operator(self) -> bool:
        return self.role == ROLE_OPERATOR

    @property
    def is_reviewer(self) -> bool:
        return self.role == ROLE_REVIEWER


class OpsAuthManager:
    """Manages operator/reviewer credentials, HMAC-signed sessions, and CSRF."""

    def __init__(
        self,
        *,
        username: str,
        password: str,
        session_secret: str = "",
        ttl_seconds: int = 28800,
        cookie_secure: bool = False,
        app_env: str = "development",
        reviewer_username: str = "",
        reviewer_password: str = "",
        reviewer_ttl_seconds: int = 7200,
        reviewer_demo_enabled: bool = True,
    ) -> None:
        self.username = username.strip()
        self.password = password
        self.ttl_seconds = ttl_seconds
        self.cookie_secure = cookie_secure
        self.app_env = app_env.lower()

        self.reviewer_username = reviewer_username.strip()
        self.reviewer_password = reviewer_password
        self.reviewer_ttl_seconds = reviewer_ttl_seconds
        self.reviewer_demo_enabled = reviewer_demo_enabled

        # Safety guard: reviewer username must never collide with operator username.
        if (
            self.username
            and self.reviewer_username
            and hmac.compare_digest(self.username, self.reviewer_username)
        ):
            logger.warning(
                "OPS_REVIEWER_USERNAME matches OPS_BASIC_AUTH_USERNAME; "
                "reviewer access disabled to prevent privilege overlap."
            )
            self.reviewer_username = ""
            self.reviewer_password = ""

        cleaned_secret = session_secret.strip()
        if cleaned_secret:
            self._secret = cleaned_secret.encode("utf-8")
        elif self.app_env == "production":
            raise RuntimeError("OPS_SESSION_SECRET is required in production.")
        else:
            logger.warning("OPS_SESSION_SECRET is not set; using an ephemeral dev signing key.")
            self._secret = secrets.token_bytes(32)

        if self.app_env == "production" and (not self.username or not self.password):
            raise RuntimeError(
                "OPS_BASIC_AUTH_USERNAME and OPS_BASIC_AUTH_PASSWORD are required in production."
            )

    @property
    def is_configured(self) -> bool:
        """Return True when operator credentials are configured."""
        return bool(self.username and self.password)

    @property
    def is_reviewer_configured(self) -> bool:
        """Return True when dedicated read-only reviewer credentials are configured."""
        return bool(self.reviewer_username and self.reviewer_password)

    @property
    def is_demo_login_enabled(self) -> bool:
        """Return True when the one-click read-only demo login button is enabled."""
        return self.is_reviewer_configured and self.reviewer_demo_enabled

    def authenticate_credentials(self, username: str, password: str) -> str | None:
        """Verify credentials in constant time and return role or ``None``."""
        cleaned = username.strip()
        if self.is_configured:
            user_ok = hmac.compare_digest(cleaned, self.username)
            pass_ok = hmac.compare_digest(password, self.password)
            if user_ok and pass_ok:
                return ROLE_OPERATOR
        if self.is_reviewer_configured:
            user_ok = hmac.compare_digest(cleaned, self.reviewer_username)
            pass_ok = hmac.compare_digest(password, self.reviewer_password)
            if user_ok and pass_ok:
                return ROLE_REVIEWER
        return None

    def verify_credentials(self, username: str, password: str) -> bool:
        """Return True if credentials match an operator or reviewer account."""
        return self.authenticate_credentials(username, password) is not None

    def session_ttl_for_role(self, role: str) -> int:
        """Return cookie TTL in seconds for the given role."""
        return self.reviewer_ttl_seconds if role == ROLE_REVIEWER else self.ttl_seconds

    def _sign(self, payload_b64: str) -> str:
        sig = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")

    def create_session_token(
        self,
        username: str,
        *,
        role: str = ROLE_OPERATOR,
    ) -> tuple[str, str]:
        """Return ``(signed_cookie_token, csrf_token)`` for an authenticated user."""
        if role not in VALID_ROLES:
            raise ValueError(f"Unsupported session role: {role}")
        csrf = secrets.token_urlsafe(24)
        payload = {
            "u": username,
            "r": role,
            "csrf": csrf,
            "exp": int(time.time()) + self.session_ttl_for_role(role),
        }
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        return f"{payload_b64}.{self._sign(payload_b64)}", csrf

    def parse_session_token(self, token: str | None) -> OpsUser | None:
        """Verify signature, role, and expiry and return ``OpsUser`` or ``None``."""
        if not token or "." not in token:
            return None
        parts = token.split(".", 1)
        if len(parts) != 2:
            return None
        payload_b64, sig = parts
        expected_sig = self._sign(payload_b64)
        if not hmac.compare_digest(sig, expected_sig):
            return None
        try:
            padded = payload_b64 + "=" * (-len(payload_b64) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        username = str(data.get("u", "")).strip()
        role = str(data.get("r", "")).strip()
        csrf = str(data.get("csrf", ""))
        if not username or role not in VALID_ROLES or not csrf:
            return None
        return OpsUser(username=username, role=role, csrf_token=csrf, auth_method="session")

    def parse_basic_auth(self, header_value: str | None) -> OpsUser | None:
        """Parse and verify an HTTP Basic Authorization header."""
        if not header_value or not header_value.lower().startswith("basic "):
            return None
        encoded = header_value[6:].strip()
        try:
            decoded = base64.b64decode(encoded).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
        if ":" not in decoded:
            return None
        username, password = decoded.split(":", 1)
        role = self.authenticate_credentials(username, password)
        if role is None:
            return None
        return OpsUser(username=username.strip(), role=role, csrf_token="", auth_method="basic")

    def verify_csrf(self, user: OpsUser, submitted_token: str | None) -> bool:
        """Verify per-session CSRF token (exempt only for stateless Basic auth)."""
        if user.auth_method == "basic":
            return True
        if not submitted_token or not user.csrf_token:
            return False
        return hmac.compare_digest(submitted_token, user.csrf_token)


def get_auth_manager(request: Request) -> OpsAuthManager:
    """Retrieve the configured ``OpsAuthManager`` from app state."""
    return request.app.state.ops_auth


def authenticate_request(request: Request) -> OpsUser | None:
    """Return authenticated ``OpsUser`` from session cookie or Basic auth header."""
    auth = get_auth_manager(request)
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    user = auth.parse_session_token(cookie_token)
    if user is not None:
        return user
    return auth.parse_basic_auth(request.headers.get("authorization"))


def require_api_auth(request: Request) -> OpsUser:
    """FastAPI dependency allowing authenticated operators or read-only reviewers."""
    user = authenticate_request(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
            headers={"WWW-Authenticate": 'Basic realm="Dellivery Ops"'},
        )
    return user


def require_operator_api_auth(request: Request) -> OpsUser:
    """FastAPI dependency restricting mutating API endpoints to operators only."""
    user = require_api_auth(request)
    if not user.is_operator:
        raise HTTPException(
            status_code=403,
            detail="Read-only reviewer demo account cannot perform write operations.",
        )
    return user


def require_csrf(request: Request, user: OpsUser, form_token: str | None = None) -> None:
    """Raise HTTP 403 if CSRF validation fails on an Ops Console POST."""
    auth = get_auth_manager(request)
    header_token = request.headers.get("x-csrf-token")
    candidate = form_token or header_token
    if not auth.verify_csrf(user, candidate):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
