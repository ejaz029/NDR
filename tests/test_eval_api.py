"""Contract tests for the exact challenge evaluation API endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
from app.core.config import Settings
from app.core.crypto import KeyVault
from app.main import create_app
from app.tms.client import TmsClient
from app.tms.rate_limiter import PerKeyRateLimiter
from fastapi.testclient import TestClient
from tests.test_agent_flows import FakeTmsServer

FIXED_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


def _make_app_client(tmp_path: Path, server: FakeTmsServer) -> TestClient:
    db_path = tmp_path / "eval_api.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        app_encryption_key=KeyVault.generate_key(),
    )

    class _FakeClock:
        def __init__(self) -> None:
            self.now = 0.0

        def time(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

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

    application = create_app(
        settings=settings, tms_client_factory=factory, now_fn=lambda: FIXED_NOW
    )
    return TestClient(application)


def test_healthz(tmp_path: Path) -> None:
    server = FakeTmsServer()
    client = _make_app_client(tmp_path, server)
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_eval_endpoints_exact_contract_and_tms_writeback(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr("DLV-EVAL-1", "CUSTOMER_NOT_REACHABLE", preferred_language="hinglish")
    client = _make_app_client(tmp_path, server)

    # Exact POST /api/eval/conversations contract
    start_resp = client.post(
        "/api/eval/conversations",
        json={"awb": "DLV-EVAL-1", "tms_api_key": "evaluator-key-123"},
    )
    assert start_resp.status_code == 200
    start_body = start_resp.json()
    assert set(start_body.keys()) == {"conversation_id", "messages"}
    assert isinstance(start_body["conversation_id"], str)
    assert isinstance(start_body["messages"], list) and len(start_body["messages"]) == 1
    assert set(start_body["messages"][0].keys()) == {"text"}

    cid = start_body["conversation_id"]

    # Turn 1: provide slot -> NO TMS write yet
    m1 = client.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "Parso shaam ko bhej do"},
    )
    assert m1.status_code == 200
    assert set(m1.json().keys()) == {"messages"}
    assert server.write_requests == []

    # Turn 2: confirm -> TMS updated synchronously before reply returns!
    m2 = client.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "Haan sahi hai"},
    )
    assert m2.status_code == 200
    body2 = m2.json()
    assert set(body2.keys()) == {"messages"}
    assert all(set(msg.keys()) == {"text"} for msg in body2["messages"])
    assert server.shipments["DLV-EVAL-1"]["status"] == "REATTEMPT_SCHEDULED"
    assert server.shipments["DLV-EVAL-1"]["next_attempt"] == {
        "date": "2026-12-23",
        "slot": "evening",
    }


def test_eval_endpoints_404_for_missing_awb_or_conversation(tmp_path: Path) -> None:
    server = FakeTmsServer()
    client = _make_app_client(tmp_path, server)

    r_awb = client.post(
        "/api/eval/conversations",
        json={"awb": "DOES-NOT-EXIST", "tms_api_key": "evaluator-key-123"},
    )
    assert r_awb.status_code == 404

    r_conv = client.post(
        "/api/eval/conversations/missing-id/messages",
        json={"text": "Hello"},
    )
    assert r_conv.status_code == 404
