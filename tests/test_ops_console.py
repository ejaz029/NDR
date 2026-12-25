"""Comprehensive M5 tests for Operations Console, auth, CSRF, metrics, and takeover."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import httpx
from app.core.config import Settings
from app.core.crypto import KeyVault
from app.main import create_app
from app.services.takeover import (
    EVT_HUMAN_REPLY_SENT,
    EVT_HUMAN_TAKEOVER,
    EVT_RELEASED_TO_AGENT,
)
from app.tms.client import TmsClient
from app.tms.rate_limiter import PerKeyRateLimiter
from fastapi.testclient import TestClient
from tests.test_agent_flows import FakeTmsServer

FIXED_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
OPS_USER = "ops-lead"
OPS_PASS = "strong-test-pass-123"


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _make_app(tmp_path: Path, server: FakeTmsServer) -> tuple[TestClient, object]:
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'm5_ops.db').as_posix()}",
        app_encryption_key=KeyVault.generate_key(),
        ops_basic_auth_username=OPS_USER,
        ops_basic_auth_password=OPS_PASS,
        ops_session_secret="m5-test-session-secret-key-xyz",
    )
    clock = _FakeClock()
    limiter = PerKeyRateLimiter(
        max_requests=30, window_seconds=60.0, clock=clock.time, sleeper=clock.sleep
    )

    def factory(api_key: str) -> TmsClient:
        return TmsClient(
            api_key,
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


def _extract_csrf(html: str) -> str:
    match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
    assert match, "CSRF meta tag not found"
    return match.group(1)


def _login(client: TestClient) -> str:
    resp = client.post(
        "/ops/login",
        data={"username": OPS_USER, "password": OPS_PASS},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/ops"
    dash = client.get("/ops")
    assert dash.status_code == 200
    return _extract_csrf(dash.text)


def _seed_flow(client: TestClient, awb: str, turns: list[str], key: str = "secret-tms-k") -> str:
    r0 = client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": key})
    assert r0.status_code == 200
    cid = r0.json()["conversation_id"]
    for t in turns:
        r = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": t})
        assert r.status_code == 200
    return cid


def test_unauthorized_access_blocked_while_eval_api_remains_accessible(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-AUTH", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    client, engine = _make_app(tmp_path, server)

    # Ops UI redirects to login
    r_dash = client.get("/ops", follow_redirects=False)
    assert r_dash.status_code == 303
    assert r_dash.headers["location"] == "/ops/login"

    r_list = client.get("/ops/shipments", follow_redirects=False)
    assert r_list.status_code == 303

    # Partials & Shipment JSON API return 401
    assert client.get("/ops/partials/metrics").status_code == 401
    assert client.get("/ops/partials/shipments").status_code == 401
    assert client.get("/api/shipments").status_code == 401
    assert client.get("/api/shipments/AWB-AUTH").status_code == 401
    assert client.post("/api/shipments/AWB-AUTH/sync").status_code == 401

    # Wrong password rejected
    bad_login = client.post("/ops/login", data={"username": OPS_USER, "password": "wrong"})
    assert bad_login.status_code == 401

    # Exact evaluator endpoints stay open with per-request tms_api_key
    eval_r = client.post(
        "/api/eval/conversations",
        json={"awb": "AWB-AUTH", "tms_api_key": "eval-tenant-key"},
    )
    assert eval_r.status_code == 200
    assert set(eval_r.json().keys()) == {"conversation_id", "messages"}
    engine.dispose()


def test_dashboard_metrics_reflect_real_database_records(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-M1", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    server.seed_ndr("AWB-M2", "ADDRESS_ISSUE", preferred_language="en")
    server.seed_ndr("AWB-M3", "COD_NOT_READY", preferred_language="en")
    server.seed_ndr("AWB-M4", "CUSTOMER_REFUSED", preferred_language="en")
    client, engine = _make_app(tmp_path, server)

    _login(client)
    # Empty state first — zero hardcoded metrics!
    empty_html = client.get("/ops").text
    assert "No NDR shipments tracked yet" in empty_html
    assert "0.0%" in empty_html

    _seed_flow(client, "AWB-M1", ["Tomorrow morning please", "Yes, correct"])
    _seed_flow(
        client,
        "AWB-M2",
        [
            "The address is wrong. It is Flat 12, Shanti Towers, near SBI ATM, pincode 400021",
            "Yes, correct",
        ],
    )
    _seed_flow(client, "AWB-M3", ["Send UPI link", "Yes, correct"])
    _seed_flow(client, "AWB-M4", ["I don't want it anymore, return it", "Yes, correct"])

    html = client.get("/ops/partials/metrics").text
    assert "75.0%" in html  # 3 rescued / 4 contacted
    assert "CUSTOMER_NOT_REACHABLE" in html
    assert "ADDRESS_ISSUE" in html
    assert "Reattempts Scheduled</div>\n      <div class=\"kpi-value\">1</div>" in html
    assert "Address Corrections</div>\n      <div class=\"kpi-value\">1</div>" in html
    assert "Prepaid Conversions</div>\n      <div class=\"kpi-value\">1</div>" in html
    assert "RTO Confirmations</div>\n      <div class=\"kpi-value\">1</div>" in html
    assert "secret-tms-k" not in html
    engine.dispose()


def test_shipment_search_filters_and_pagination(tmp_path: Path) -> None:
    server = FakeTmsServer()
    for i in range(5):
        reason = "ADDRESS_ISSUE" if i % 2 == 0 else "CUSTOMER_NOT_REACHABLE"
        server.seed_ndr(f"DLV-PG-{i}", reason, preferred_language="en")
    client, engine = _make_app(tmp_path, server)

    csrf = _login(client)
    for i in range(5):
        _seed_flow(client, f"DLV-PG-{i}", [])

    # Page 1 with per_page=2
    p1 = client.get("/ops/shipments?page=1&per_page=2")
    assert p1.status_code == 200
    assert "page <strong>1</strong> of <strong>3</strong>" in p1.text
    assert "5 total shipments" in p1.text

    # Search by AWB substring
    s_res = client.get("/ops/shipments?search=PG-3")
    assert "DLV-PG-3" in s_res.text
    assert "DLV-PG-0" not in s_res.text

    # Filter by reason
    f_res = client.get("/ops/shipments?reason=ADDRESS_ISSUE")
    assert "DLV-PG-0" in f_res.text
    assert "DLV-PG-1" not in f_res.text

    # Logout clears session cookie
    logout = client.post("/ops/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert logout.status_code == 303
    assert client.get("/ops", follow_redirects=False).status_code == 303
    engine.dispose()


def test_human_takeover_suppresses_bot_and_records_timeline(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr(
        "AWB-HT1",
        "CUSTOMER_NOT_REACHABLE",
        preferred_language="en",
        courier_remark="Phone switched off",
    )
    client, engine = _make_app(tmp_path, server)
    csrf = _login(client)

    cid = _seed_flow(client, "AWB-HT1", ["Call 9876543210 please"], key="never-leak-this-key")

    # Detail view masks PII & hides API keys
    detail_before = client.get("/ops/shipments/AWB-HT1").text
    assert "Phone switched off" in detail_before
    assert "9876543210" not in detail_before
    assert "[PHONE_REDACTED]" in detail_before
    assert "never-leak-this-key" not in detail_before

    # CSRF check: missing token must be rejected with 403!
    no_csrf = client.post("/ops/shipments/AWB-HT1/takeover", data={})
    assert no_csrf.status_code == 403

    # Flag for human review
    r_flag = client.post(
        "/ops/shipments/AWB-HT1/flag-review",
        data={"csrf_token": csrf, "note": "Customer needs call"},
        follow_redirects=False,
    )
    assert r_flag.status_code == 303

    # Take over conversation
    r_take = client.post(
        "/ops/shipments/AWB-HT1/takeover",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r_take.status_code == 303

    # Customer sends message while human owns thread -> BOT MUST STAY SILENT!
    bot_reply = client.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "Tomorrow morning please"},
    )
    assert bot_reply.status_code == 200
    assert bot_reply.json() == {"messages": []}
    assert server.write_requests == []

    # Operator sends direct reply
    r_op = client.post(
        "/ops/shipments/AWB-HT1/reply",
        data={"csrf_token": csrf, "message": "Hi, this is Ops team. Calling you shortly."},
        follow_redirects=False,
    )
    assert r_op.status_code == 303

    # Release back to automated agent
    r_rel = client.post(
        "/ops/shipments/AWB-HT1/release",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r_rel.status_code == 303

    # Verify timeline recorded every takeover/reply/release event
    api_detail = client.get("/api/shipments/AWB-HT1", auth=(OPS_USER, OPS_PASS)).json()
    event_types = [e["event_type"] for e in api_detail["timeline"]]
    assert "HUMAN_REVIEW_REQUIRED" in event_types
    assert EVT_HUMAN_TAKEOVER in event_types
    assert EVT_HUMAN_REPLY_SENT in event_types
    assert EVT_RELEASED_TO_AGENT in event_types

    # Bot resumes responding normally after release!
    resumed = client.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "Tomorrow afternoon please"},
    )
    assert resumed.status_code == 200
    assert len(resumed.json()["messages"]) == 1
    assert "confirm" in resumed.json()["messages"][0]["text"].lower()
    engine.dispose()
