"""Tests for read-only Reviewer Demo Access (RBAC, demo login, and 403 enforcement)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import httpx
from app.core.config import Settings
from app.core.crypto import KeyVault
from app.core.security import OpsAuthManager
from app.main import create_app
from app.tms.client import TmsClient
from app.tms.rate_limiter import PerKeyRateLimiter
from fastapi.testclient import TestClient
from tests.test_agent_flows import FakeTmsServer

FIXED_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
OP_USER = "real-prod-op"
OP_PASS = "operator-secret-pass"
REV_USER = "reviewer"
REV_PASS = "reviewer-secret-pass"


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _make_app(
    tmp_path: Path,
    server: FakeTmsServer,
    *,
    demo_enabled: bool = True,
    reviewer_password: str = REV_PASS,
) -> tuple[TestClient, object]:
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'reviewer.db').as_posix()}",
        app_encryption_key=KeyVault.generate_key(),
        ops_basic_auth_username=OP_USER,
        ops_basic_auth_password=OP_PASS,
        ops_session_secret="reviewer-test-session-secret-xyz",
        ops_reviewer_username=REV_USER if reviewer_password else "",
        ops_reviewer_password=reviewer_password,
        ops_reviewer_demo_enabled=demo_enabled,
        ops_reviewer_session_ttl_seconds=3600,
    )
    clock = _FakeClock()
    limiter = PerKeyRateLimiter(
        max_requests=30, window_seconds=60.0, clock=clock.time, sleeper=clock.sleep
    )

    def factory(key: str) -> TmsClient:
        return TmsClient(
            key,
            base_url="https://tms.example.test",
            transport=httpx.MockTransport(server.handle),
            rate_limiter=limiter,
            max_retries=2,
            sleeper=clock.sleep,
            random_fn=lambda: 0.0,
            now_fn=lambda: FIXED_NOW,
        )

    app = create_app(settings=settings, tms_client_factory=factory, now_fn=lambda: FIXED_NOW)
    return TestClient(app), app.state.engine


def _seed_prepaid(client: TestClient, awb: str = "AWB-REV-1") -> str:
    r0 = client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": "tms-secret-k"})
    assert r0.status_code == 200
    cid = r0.json()["conversation_id"]
    client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Send UPI link"})
    client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes, correct"})
    return cid


def _extract_csrf(html: str) -> str:
    m = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
    assert m
    return m.group(1)


def test_reviewer_demo_login_read_only_and_password_never_in_html(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-REV-1", "COD_NOT_READY", preferred_language="en", cod_amount=499)
    client, engine = _make_app(tmp_path, server)
    _seed_prepaid(client, "AWB-REV-1")

    # Login page shows Demo Access badge & username, NEVER passwords!
    login_html = client.get("/ops/login").text
    assert "REVIEWER DEMO — READ ONLY" in login_html
    assert REV_USER in login_html
    assert REV_PASS not in login_html
    assert OP_PASS not in login_html
    assert OP_USER not in login_html

    # One-click demo login creates signed read-only session
    r_demo = client.post("/ops/demo-login", follow_redirects=False)
    assert r_demo.status_code == 303
    assert r_demo.headers["location"] == "/ops"
    cookie_hdr = r_demo.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie_hdr
    assert "samesite=lax" in cookie_hdr
    assert "max-age=3600" in cookie_hdr

    # Allowed read-only pages & APIs work
    dash = client.get("/ops")
    assert dash.status_code == 200
    assert "REVIEWER DEMO — READ ONLY" in dash.text
    csrf = _extract_csrf(dash.text)

    assert client.get("/ops/partials/metrics").status_code == 200
    assert client.get("/ops/shipments").status_code == 200
    assert client.get("/ops/partials/shipments?status=closed").status_code == 200

    detail = client.get("/ops/shipments/AWB-REV-1")
    assert detail.status_code == 200
    assert "REVIEWER DEMO — READ ONLY" in detail.text
    assert "https://pay.dellivery.example/AWB-REV-1" not in detail.text
    assert "tms-secret-k" not in detail.text
    assert "hidden in read-only demo" in detail.text

    api_list = client.get("/api/shipments")
    assert api_list.status_code == 200
    assert api_list.json()["items"][0]["payment_link"] == "[HIDDEN_IN_REVIEWER_DEMO]"

    api_detail = client.get("/api/shipments/AWB-REV-1")
    assert api_detail.status_code == 200
    assert api_detail.json()["payment_link"] == "[HIDDEN_IN_REVIEWER_DEMO]"

    api_convs = client.get("/api/shipments/AWB-REV-1/conversations")
    assert api_convs.status_code == 200
    assert "tms-secret-k" not in api_convs.text

    # EVERY mutating endpoint MUST return 403 even WITH valid CSRF token!
    for path, data in (
        ("/ops/shipments/AWB-REV-1/flag-review", {"csrf_token": csrf, "note": "x"}),
        ("/ops/shipments/AWB-REV-1/takeover", {"csrf_token": csrf}),
        ("/ops/shipments/AWB-REV-1/reply", {"csrf_token": csrf, "message": "hi"}),
        ("/ops/shipments/AWB-REV-1/release", {"csrf_token": csrf}),
        ("/ops/shipments/AWB-REV-1/sync", {"csrf_token": csrf}),
    ):
        resp = client.post(path, data=data, follow_redirects=False)
        assert resp.status_code == 403, f"Expected 403 on {path}, got {resp.status_code}"

    # Mutating JSON API also rejects reviewer (both session cookie AND Basic auth)
    assert client.post("/api/shipments/AWB-REV-1/sync").status_code == 403
    assert (
        client.post("/api/shipments/AWB-REV-1/sync", auth=(REV_USER, REV_PASS)).status_code == 403
    )

    # Logout works cleanly for reviewer
    assert (
        client.post("/ops/logout", data={"csrf_token": csrf}, follow_redirects=False).status_code
        == 303
    )
    assert client.get("/ops", follow_redirects=False).status_code == 303
    engine.dispose()


def test_reviewer_manual_login_and_operator_still_full_access(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-OP-1", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    client, engine = _make_app(tmp_path, server)
    _seed_prepaid(client, "AWB-OP-1")

    # Manual reviewer credential login still gets read-only role
    r_rev = client.post(
        "/ops/login",
        data={"username": REV_USER, "password": REV_PASS},
        follow_redirects=False,
    )
    assert r_rev.status_code == 303
    rev_csrf = _extract_csrf(client.get("/ops").text)
    assert (
        client.post("/ops/shipments/AWB-OP-1/takeover", data={"csrf_token": rev_csrf}).status_code
        == 403
    )
    client.post("/ops/logout", data={"csrf_token": rev_csrf})

    # Operator login retains full permissions
    r_op = client.post(
        "/ops/login",
        data={"username": OP_USER, "password": OP_PASS},
        follow_redirects=False,
    )
    assert r_op.status_code == 303
    op_dash = client.get("/ops")
    assert "REVIEWER DEMO — READ ONLY" not in op_dash.text
    op_csrf = _extract_csrf(op_dash.text)
    assert (
        client.post(
            "/ops/shipments/AWB-OP-1/takeover",
            data={"csrf_token": op_csrf},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        client.post("/api/shipments/AWB-OP-1/sync", auth=(OP_USER, OP_PASS)).status_code == 200
    )
    engine.dispose()


def test_demo_login_disabled_fails_closed(tmp_path: Path) -> None:
    server = FakeTmsServer()
    client, engine = _make_app(tmp_path, server, demo_enabled=False)
    assert "Demo Access" not in client.get("/ops/login").text
    assert client.post("/ops/demo-login").status_code == 403
    engine.dispose()


def test_reviewer_username_matching_operator_is_rejected() -> None:
    auth = OpsAuthManager(
        username="admin",
        password="op-password",
        session_secret="test-secret",
        reviewer_username="admin",
        reviewer_password="rev-password",
    )
    assert auth.is_reviewer_configured is False
    assert auth.authenticate_credentials("admin", "rev-password") is None
    assert auth.authenticate_credentials("admin", "op-password") == "operator"
