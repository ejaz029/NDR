"""Comprehensive M4 tests for shipment tracking, timeline, TMS sync, and APIs."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
from app.core.config import Settings
from app.core.crypto import KeyVault
from app.core.db import create_db_engine, create_session_factory, init_db
from app.main import create_app
from app.services.shipment_tracker import (
    EVT_ADDRESS_UPDATED,
    EVT_CONVERSATION_STARTED,
    EVT_CUSTOMER_CONTACTED,
    EVT_CUSTOMER_OPTED_OUT,
    EVT_CUSTOMER_RESPONSE_RECEIVED,
    EVT_HUMAN_REVIEW_REQUIRED,
    EVT_NDR_RECEIVED,
    EVT_PAYMENT_LINK_SENT,
    EVT_REATTEMPT_SCHEDULED,
    EVT_RTO_CONFIRMED,
    EVT_WRITE_RECONCILED,
    ShipmentTracker,
)
from app.tms.client import TmsClient
from app.tms.rate_limiter import PerKeyRateLimiter
from fastapi.testclient import TestClient
from tests.test_agent_flows import FakeTmsServer

FIXED_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _make_client(
    db_path: Path,
    server: FakeTmsServer,
    *,
    fernet_key: str | None = None,
) -> tuple[TestClient, str, object]:
    key = fernet_key or KeyVault.generate_key()
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        app_encryption_key=key,
        ops_basic_auth_username="ops-admin",
        ops_basic_auth_password="test-ops-password",
        ops_session_secret="test-session-secret-32-chars-min",
    )
    clock = _FakeClock()
    limiter = PerKeyRateLimiter(
        max_requests=30,
        window_seconds=60.0,
        clock=clock.time,
        sleeper=clock.sleep,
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
    client = TestClient(app)
    client.auth = ("ops-admin", "test-ops-password")
    return client, key, app.state.engine


def _run_eval_flow(client: TestClient, awb: str, turns: list[str], key: str = "eval-k1") -> str:
    r0 = client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": key})
    assert r0.status_code == 200
    cid = r0.json()["conversation_id"]
    for t in turns:
        resp = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": t})
        assert resp.status_code == 200
    return cid


def test_all_five_writeback_outcomes_tracked_with_timeline(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-RE", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    server.seed_ndr("AWB-AD", "ADDRESS_ISSUE", preferred_language="en", city="Mumbai")
    server.seed_ndr("AWB-PP", "COD_NOT_READY", preferred_language="en", cod_amount=599)
    server.seed_ndr("AWB-RT", "CUSTOMER_REFUSED", preferred_language="en")
    server.seed_ndr("AWB-OP", "CUSTOMER_NOT_REACHABLE", preferred_language="en")

    client, _, engine = _make_client(tmp_path / "m4_all.db", server)

    _run_eval_flow(client, "AWB-RE", ["Tomorrow morning please", "Yes, correct"])
    _run_eval_flow(
        client,
        "AWB-AD",
        [
            "The address is wrong. It is Flat 12, Shanti Towers, near SBI ATM, pincode 400021",
            "Yes, correct",
        ],
    )
    _run_eval_flow(client, "AWB-PP", ["Send me a UPI link", "Yes, correct"])
    _run_eval_flow(client, "AWB-RT", ["I don't want it anymore, return it", "Yes, correct"])
    _run_eval_flow(client, "AWB-OP", ["STOP"])

    # Verify each shipment & exact timeline events
    d_re = client.get("/api/shipments/AWB-RE").json()
    assert d_re["final_outcome"] == "REATTEMPT_SCHEDULED"
    assert d_re["ndr_status"] == "closed"
    assert d_re["reattempt_date"] == "2026-12-22"
    assert d_re["reattempt_slot"] == "morning"
    re_events = [e["event_type"] for e in d_re["timeline"]]
    assert re_events[:3] == [EVT_NDR_RECEIVED, EVT_CONVERSATION_STARTED, EVT_CUSTOMER_CONTACTED]
    assert re_events.count(EVT_CUSTOMER_RESPONSE_RECEIVED) == 2
    assert re_events[-1] == EVT_REATTEMPT_SCHEDULED

    d_ad = client.get("/api/shipments/AWB-AD").json()
    assert d_ad["final_outcome"] == "ADDRESS_UPDATED"
    assert d_ad["address_updated"] is True
    assert d_ad["address_pincode"] == "400021"
    assert EVT_ADDRESS_UPDATED in [e["event_type"] for e in d_ad["timeline"]]

    d_pp = client.get("/api/shipments/AWB-PP").json()
    assert d_pp["final_outcome"] == "PREPAID_PENDING"
    assert d_pp["payment_mode"] == "PREPAID_PENDING"
    assert d_pp["payment_link"] == "https://pay.dellivery.example/AWB-PP"
    assert EVT_PAYMENT_LINK_SENT in [e["event_type"] for e in d_pp["timeline"]]

    d_rt = client.get("/api/shipments/AWB-RT").json()
    assert d_rt["final_outcome"] == "RTO_CONFIRMED"
    assert d_rt["rto_status"] == "confirmed"
    assert d_rt["tms_status"] == "RTO_CONFIRMED"
    assert EVT_RTO_CONFIRMED in [e["event_type"] for e in d_rt["timeline"]]

    d_op = client.get("/api/shipments/AWB-OP").json()
    assert d_op["final_outcome"] == "OPTED_OUT"
    assert d_op["opted_out"] is True
    assert d_op["contact_status"] == "opted_out"
    assert EVT_CUSTOMER_OPTED_OUT in [e["event_type"] for e in d_op["timeline"]]

    # Verify list & filtering endpoints
    all_closed = client.get("/api/shipments?status=closed").json()
    assert all_closed["total"] == 5
    only_rto = client.get("/api/shipments?outcome=RTO_CONFIRMED").json()
    assert [i["awb"] for i in only_rto["items"]] == ["AWB-RT"]
    only_opt = client.get("/api/shipments?contact_status=opted_out").json()
    assert [i["awb"] for i in only_opt["items"]] == ["AWB-OP"]

    engine.dispose()


def test_duplicate_event_prevention_and_tms_sync_reconciliation(tmp_path: Path) -> None:
    server = FakeTmsServer(fail_writes=True)
    server.seed_ndr("AWB-AMB", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    client, _, engine = _make_client(tmp_path / "m4_sync.db", server)

    _run_eval_flow(client, "AWB-AMB", ["Tomorrow evening please", "Yes, correct"])

    # Write failed -> MUST NOT falsely mark shipment as rescued!
    before = client.get("/api/shipments/AWB-AMB").json()
    assert before["ndr_status"] == "open"
    assert before["final_outcome"] == "NEEDS_HUMAN_REVIEW"
    assert EVT_HUMAN_REVIEW_REQUIRED in [e["event_type"] for e in before["timeline"]]
    assert EVT_REATTEMPT_SCHEDULED not in [e["event_type"] for e in before["timeline"]]

    # Simulate TMS actually had committed the write -> reconcile via /sync
    server.shipments["AWB-AMB"]["status"] = "REATTEMPT_SCHEDULED"
    server.shipments["AWB-AMB"]["next_attempt"] = {"date": "2026-12-22", "slot": "evening"}

    synced1 = client.post("/api/shipments/AWB-AMB/sync")
    assert synced1.status_code == 200
    body1 = synced1.json()
    assert body1["tms_status"] == "REATTEMPT_SCHEDULED"
    assert body1["reattempt_date"] == "2026-12-22"
    assert body1["ndr_status"] == "closed"
    events1 = [e["event_type"] for e in body1["timeline"]]
    assert events1.count(EVT_REATTEMPT_SCHEDULED) == 1
    assert events1.count(EVT_WRITE_RECONCILED) == 1

    # Second sync MUST NOT duplicate timeline events!
    synced2 = client.post("/api/shipments/AWB-AMB/sync").json()
    events2 = [e["event_type"] for e in synced2["timeline"]]
    assert len(events2) == len(events1)
    assert events2.count(EVT_REATTEMPT_SCHEDULED) == 1

    engine.dispose()


def test_opt_out_failure_flags_human_review_without_closing_open_ndr(tmp_path: Path) -> None:
    server = FakeTmsServer(fail_writes=True)
    server.seed_ndr("AWB-OPF", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    client, _, engine = _make_client(tmp_path / "m4_opf.db", server)

    _run_eval_flow(client, "AWB-OPF", ["STOP"])
    detail = client.get("/api/shipments/AWB-OPF").json()
    assert detail["opted_out"] is True
    assert detail["contact_status"] == "opted_out"
    assert detail["ndr_status"] == "open"  # TMS sync failed, kept open for ops!
    events = [e["event_type"] for e in detail["timeline"]]
    assert EVT_CUSTOMER_OPTED_OUT in events
    assert EVT_HUMAN_REVIEW_REQUIRED in events
    engine.dispose()


def test_conversation_linkage_redacts_pii_and_omits_keys(tmp_path: Path) -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-PII", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    client, _, engine = _make_client(tmp_path / "m4_pii.db", server)

    cid = _run_eval_flow(
        client,
        "AWB-PII",
        ["Call me on 9876543210 tomorrow morning", "Yes, correct"],
        key="super-secret-eval-key",
    )

    conv_resp = client.get("/api/shipments/AWB-PII/conversations")
    assert conv_resp.status_code == 200
    payload = conv_resp.text
    assert cid in payload
    assert "9876543210" not in payload
    assert "super-secret-eval-key" not in payload
    assert "[PHONE_REDACTED]" in payload

    # Timeline metadata must also contain zero secrets or raw phones
    detail_text = client.get("/api/shipments/AWB-PII").text
    assert "9876543210" not in detail_text
    assert "super-secret-eval-key" not in detail_text

    # 404 for unknown shipment
    assert client.get("/api/shipments/NO-SUCH-AWB").status_code == 404
    assert client.get("/api/shipments/NO-SUCH-AWB/conversations").status_code == 404
    engine.dispose()


def test_shipment_and_timeline_survive_database_restart(tmp_path: Path) -> None:
    db_file = tmp_path / "m4_restart.db"
    server = FakeTmsServer()
    server.seed_ndr("AWB-RST4", "CUSTOMER_NOT_REACHABLE", preferred_language="en")

    client1, fernet_key, engine1 = _make_client(db_file, server)
    cid = _run_eval_flow(client1, "AWB-RST4", ["Tomorrow afternoon please", "Yes, correct"])
    engine1.dispose()

    # Fresh app, engine, session factory against same DB file
    client2, _, engine2 = _make_client(db_file, server, fernet_key=fernet_key)
    detail = client2.get("/api/shipments/AWB-RST4").json()
    assert detail["conversation_id"] == cid
    assert detail["final_outcome"] == "REATTEMPT_SCHEDULED"
    assert detail["reattempt_slot"] == "afternoon"
    assert len(detail["timeline"]) >= 5
    engine2.dispose()


def test_tracker_dedup_key_prevents_duplicate_events_directly(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'dedup.db').as_posix()}")
    init_db(engine)
    session = create_session_factory(engine)()
    from app.models.conversation import Tenant
    from app.schemas.tms import TmsNdrEvent

    tenant = Tenant(tms_key_hash="h1", tms_key_enc="enc")
    session.add(tenant)
    session.flush()
    ndr = TmsNdrEvent.model_validate(
        {
            "ndr_id": "NDR1",
            "awb": "AWB-D1",
            "brand": "Wakefit",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "No answer",
            "attempt_no": 1,
            "attempted_at": "2026-12-21T08:00:00Z",
            "payment_mode": "COD",
            "cod_amount": 399,
            "customer": {"name": "Buyer", "phone": "9000000000"},
            "address": {"line1": "10 St", "city": "Mumbai", "pincode": "400013"},
            "items": [{"sku": "S1", "name": "Pillow", "qty": 1}],
        }
    )
    tracker = ShipmentTracker(session)
    s1 = tracker.upsert_from_ndr(tenant_id=tenant.id, ndr=ndr)
    s2 = tracker.upsert_from_ndr(tenant_id=tenant.id, ndr=ndr)
    session.commit()
    assert s1.id == s2.id
    assert len(tracker.get_timeline(s1.id)) == 1
    session.close()
    engine.dispose()
