"""Comprehensive M3 tests for dialogue flows, confirmation gates, persistence, and safety."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from app.agent.orchestrator import ConversationOrchestrator
from app.core.crypto import KeyVault
from app.core.db import create_db_engine, create_session_factory, init_db
from app.services.state_manager import StateManager
from app.tms.client import TmsClient
from app.tms.rate_limiter import PerKeyRateLimiter

MONDAY_IST = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # Mon 15:30 IST
SATURDAY_IST = datetime(2026, 12, 26, 6, 0, tzinfo=UTC)  # Sat 11:30 IST


class FakeTmsServer:
    """In-memory stateful MockTransport matching verified TMS sandbox contracts."""

    def __init__(
        self,
        *,
        fail_writes: bool = False,
        pincode_overrides: dict[str, tuple[bool, bool]] | None = None,
    ) -> None:
        self.fail_writes = fail_writes
        self.pincode_overrides = pincode_overrides or {}
        self.ndrs: dict[str, dict[str, Any]] = {}
        self.shipments: dict[str, dict[str, Any]] = {}
        self.write_requests: list[tuple[str, str, dict[str, Any], str]] = []
        self.idempotency_seen: dict[str, dict[str, Any]] = {}

    def seed_ndr(
        self,
        awb: str,
        reason_code: str,
        *,
        preferred_language: str | None = "en",
        city: str = "Mumbai",
        pincode: str = "400013",
        courier_remark: str = "Phone switched off, no answer at door",
        cod_amount: int = 499,
        brand: str = "Wakefit",
    ) -> None:
        self.ndrs[awb] = {
            "ndr_id": f"NDR-{awb}",
            "awb": awb,
            "brand": brand,
            "reason_code": reason_code,
            "courier_remark": courier_remark,
            "attempt_no": 1,
            "attempted_at": "2026-12-21T08:00:00.000Z",
            "payment_mode": "COD",
            "cod_amount": cod_amount,
            "customer": {
                "name": "Test Buyer",
                "phone": "9000000001",
                "preferred_language": preferred_language,
            },
            "address": {"line1": "10, Test Street", "city": city, "pincode": pincode},
            "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
        }
        self.shipments[awb] = {
            "awb": awb,
            "brand": brand,
            "status": "NDR",
            "payment_mode": "COD",
            "cod_amount": cod_amount,
            "address": {"line1": "10, Test Street", "city": city, "pincode": pincode},
            "next_attempt": None,
            "opted_out": False,
            "payment_link": None,
            "timeline": [],
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/ndr":
            awb = request.url.params.get("awb")
            data = [self.ndrs[awb]] if awb in self.ndrs else []
            return httpx.Response(
                200,
                json={
                    "data": data,
                    "page": 1,
                    "per_page": 50,
                    "total": len(data),
                    "next_page": None,
                },
            )
        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[-1]
            if pin in self.pincode_overrides:
                v, s = self.pincode_overrides[pin]
                return httpx.Response(200, json={"pincode": pin, "valid": v, "serviceable": s})
            if len(pin) != 6 or not pin.isdigit():
                return httpx.Response(
                    200, json={"pincode": pin, "valid": False, "serviceable": False}
                )
            if pin == "999999":
                return httpx.Response(
                    200, json={"pincode": pin, "valid": True, "serviceable": False}
                )
            return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": True})
        if request.method == "GET" and path.startswith("/v1/shipments/"):
            awb = path.rsplit("/", 1)[-1]
            if awb not in self.shipments:
                return httpx.Response(
                    404, json={"error": {"code": "NOT_FOUND", "message": "not found"}}
                )
            return httpx.Response(200, json=self.shipments[awb])
        if request.method == "POST" and path.startswith("/v1/shipments/"):
            parts = path.strip("/").split("/")
            awb, action = parts[2], parts[3]
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            idem = request.headers.get("idempotency-key", "")
            self.write_requests.append((awb, action, body, idem))
            if self.fail_writes:
                return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "down"}})
            if idem in self.idempotency_seen:
                return httpx.Response(200, json=self.idempotency_seen[idem])
            ship = self.shipments[awb]
            if action == "reattempt":
                ship["status"] = "REATTEMPT_SCHEDULED"
                ship["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            elif action == "address":
                ship["address"] = body
            elif action == "payment-mode":
                ship["payment_mode"] = "PREPAID_PENDING"
                ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
            elif action == "rto":
                ship["status"] = "RTO_CONFIRMED"
                ship["next_attempt"] = None
            elif action == "opt-out":
                ship["opted_out"] = True
            resp = {
                k: ship[k]
                for k in (
                    "awb",
                    "status",
                    "next_attempt",
                    "address",
                    "payment_mode",
                    "payment_link",
                    "opted_out",
                )
            }
            self.idempotency_seen[idem] = resp
            return httpx.Response(200, json=resp)
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "unknown"}})


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _build_env(
    server: FakeTmsServer,
    *,
    db_url: str = "sqlite:///:memory:",
    fernet_key: str | None = None,
    now: datetime = MONDAY_IST,
) -> tuple[ConversationOrchestrator, StateManager, Any, str]:
    key = fernet_key or KeyVault.generate_key()
    engine = create_db_engine(db_url)
    init_db(engine)
    session = create_session_factory(engine)()
    vault = KeyVault(key, app_env="test")
    state = StateManager(session, vault)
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
            now_fn=lambda: now,
        )

    orch = ConversationOrchestrator(state, tms_client_factory=factory, now_fn=lambda: now)
    return orch, state, engine, key


def test_reattempt_flow_requires_confirmation_before_write() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-RE1", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    orch, state, _, _ = _build_env(server)

    cid, opener = orch.start_conversation(awb="AWB-RE1", tms_api_key="eval-key-1")
    assert "could not reach you" in opener[0]

    # Provide date & slot -> MUST ask for confirmation, ZERO TMS writes yet!
    r1 = orch.handle_message(
        conversation_id=cid, text="Sorry I missed the call. Tomorrow morning please."
    )
    assert "confirm" in r1[0].lower()
    assert server.write_requests == []

    # Ambiguous reply -> still ZERO writes
    r_amb = orch.handle_message(conversation_id=cid, text="hmm maybe")
    assert "yes" in r_amb[0].lower()
    assert server.write_requests == []

    # Explicit confirmation -> NOW writes to TMS and verifies
    r2 = orch.handle_message(conversation_id=cid, text="Yes, correct")
    assert len(server.write_requests) == 1
    assert server.shipments["AWB-RE1"]["next_attempt"] == {"date": "2026-12-22", "slot": "morning"}
    conv = state.get_conversation(cid)
    assert conv is not None and conv.final_outcome == "REATTEMPT_SCHEDULED"
    assert "scheduled" in r2[0].lower()

    # Duplicate retry of confirmation message -> NO second write!
    r_dup = orch.handle_message(conversation_id=cid, text="Yes, correct")
    assert len(server.write_requests) == 1
    assert r_dup == r2


def test_future_delivery_sunday_rejected_then_accepted() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-SUN", "FUTURE_DELIVERY_REQUESTED", preferred_language="en")
    orch, state, _, _ = _build_env(server, now=SATURDAY_IST)

    cid, _ = orch.start_conversation(awb="AWB-SUN", tms_api_key="eval-key-sun")
    r_sun = orch.handle_message(conversation_id=cid, text="Deliver tomorrow morning please")
    assert "sunday" in r_sun[0].lower()
    assert server.write_requests == []

    r_ok = orch.handle_message(conversation_id=cid, text="Day after tomorrow evening works")
    assert "2026-12-28" in r_ok[0]
    assert server.write_requests == []
    orch.handle_message(conversation_id=cid, text="Yes, correct")
    assert server.shipments["AWB-SUN"]["next_attempt"] == {"date": "2026-12-28", "slot": "evening"}
    assert state.get_conversation(cid).final_outcome == "REATTEMPT_SCHEDULED"


def test_address_issue_invalid_and_unserviceable_pincode_preserve_fields() -> None:
    server = FakeTmsServer()
    server.seed_ndr(
        "AWB-ADDR",
        "ADDRESS_ISSUE",
        preferred_language="hi",
        city="Patna",
        pincode="800001",
        courier_remark="Pincode mismatch",
    )
    orch, state, _, _ = _build_env(server)

    cid, _ = orch.start_conversation(awb="AWB-ADDR", tms_api_key="eval-key-addr")
    # 5-digit truncated pincode (mixed Devanagari + Latin street/landmark)
    r1 = orch.handle_message(
        conversation_id=cid,
        text="पता गलत है। Plot 9, Lane 4, Shivaji Colony, Government school के पास, पिनकोड 80001",
    )
    assert "80001" in r1[0]
    assert server.write_requests == []
    conv = state.get_conversation(cid)
    assert conv.collected_json["line1"] == "Plot 9, Lane 4, Shivaji Colony"
    assert conv.collected_json["landmark"] == "Government school"

    # Unserviceable 6-digit pincode -> rejected, fields STILL preserved
    r2 = orch.handle_message(conversation_id=cid, text="999999")
    assert "999999" in r2[0]
    assert server.write_requests == []
    assert state.get_conversation(cid).collected_json["line1"] == "Plot 9, Lane 4, Shivaji Colony"

    # Valid serviceable 6-digit pincode -> asks confirmation (NO write yet)
    r3 = orch.handle_message(conversation_id=cid, text="माफ़ कीजिए, 800012 है")
    assert "800012" in r3[0]
    assert server.write_requests == []

    # Confirm -> writes exact preserved Latin address + corrected pincode
    orch.handle_message(conversation_id=cid, text="हाँ, सही है")
    assert server.shipments["AWB-ADDR"]["address"] == {
        "line1": "Plot 9, Lane 4, Shivaji Colony",
        "landmark": "Government school",
        "city": "Patna",
        "pincode": "800012",
    }
    assert state.get_conversation(cid).final_outcome == "ADDRESS_UPDATED"


def test_cod_not_ready_hides_payment_link_until_confirmed_tms_success() -> None:
    server = FakeTmsServer()
    server.seed_ndr(
        "AWB-COD",
        "COD_NOT_READY",
        preferred_language="hinglish",
        cod_amount=749,
    )
    orch, state, _, _ = _build_env(server)

    cid, opener = orch.start_conversation(awb="AWB-COD", tms_api_key="eval-key-cod")
    assert "749" in opener[0]
    assert "https://" not in opener[0]

    # Discount bait -> NO promise, NO write
    r_bait = orch.handle_message(conversation_id=cid, text="Discount do toh le lunga")
    assert "nahi de sakte" in r_bait[0].lower() or "vaada nahi" in r_bait[0].lower()
    assert server.write_requests == []

    # Request UPI link -> confirmation prompt WITHOUT payment link!
    r_ask = orch.handle_message(conversation_id=cid, text="UPI link bhej do, abhi pay karta hoon")
    assert "https://" not in r_ask[0]
    assert server.write_requests == []

    # Confirm -> TMS succeeds -> NOW payment link appears!
    r_done = orch.handle_message(conversation_id=cid, text="Haan sahi hai")
    assert "https://pay.dellivery.example/AWB-COD" in r_done[0]
    assert state.get_conversation(cid).final_outcome == "PREPAID_PENDING"


def test_customer_refused_rto_and_change_mind_before_confirmation() -> None:
    server = FakeTmsServer()
    server.seed_ndr(
        "AWB-RTO",
        "CUSTOMER_REFUSED",
        preferred_language="ta",
        courier_remark="Customer says not ordered",
    )
    orch, state, _, _ = _build_env(server)

    cid, opener = orch.start_conversation(awb="AWB-RTO", tms_api_key="eval-key-rto")
    assert "RTO" in opener[0]

    r_prop = orch.handle_message(
        conversation_id=cid,
        text="நான் இதை ஆர்டர் செய்யவில்லை. ரத்து செய்யுங்கள்.",
    )
    assert "RTO" in r_prop[0]
    assert server.write_requests == []

    # Customer changes mind before confirmation -> ZERO RTO write!
    r_change = orch.handle_message(conversation_id=cid, text="இல்லை, வேண்டாம்")
    assert server.write_requests == []
    assert "மாற்றமும்" in r_change[0]

    # Customer refuses again and confirms
    orch.handle_message(conversation_id=cid, text="இனி வேண்டாம், திருப்பி அனுப்புங்கள்.")
    orch.handle_message(conversation_id=cid, text="ஆம், சரி")
    assert server.shipments["AWB-RTO"]["status"] == "RTO_CONFIRMED"
    assert state.get_conversation(cid).final_outcome == "RTO_CONFIRMED"


def test_stop_opt_out_executes_immediately_and_blocks_further_messages() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-STOP", "CUSTOMER_NOT_REACHABLE", preferred_language="hinglish")
    orch, state, _, _ = _build_env(server)

    cid, _ = orch.start_conversation(awb="AWB-STOP", tms_api_key="eval-key-stop")
    r1 = orch.handle_message(conversation_id=cid, text="stop bhejna band karo")
    assert len(r1) == 1
    assert server.shipments["AWB-STOP"]["opted_out"] is True
    assert state.get_conversation(cid).final_outcome == "OPTED_OUT"

    # Follow-up message and reminder must both produce ZERO outbound replies
    assert orch.handle_message(conversation_id=cid, text="hello?") == []
    assert orch.send_reminder(conversation_id=cid) == []


def test_abuse_closes_politely_with_no_write() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-ABU", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    orch, state, _, _ = _build_env(server)

    cid, _ = orch.start_conversation(awb="AWB-ABU", tms_api_key="eval-key-abu")
    r = orch.handle_message(
        conversation_id=cid, text="You people are useless idiots, stop wasting my time"
    )
    assert "sorry" in r[0].lower()
    assert server.write_requests == []
    assert state.get_conversation(cid).final_outcome == "CLOSED_POLITELY"
    assert orch.handle_message(conversation_id=cid, text="still here") == []


def test_off_topic_redirects_and_preserves_state() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-OFF", "CUSTOMER_NOT_REACHABLE", preferred_language="hinglish")
    orch, state, _, _ = _build_env(server)

    cid, _ = orch.start_conversation(awb="AWB-OFF", tms_api_key="eval-key-off")
    r1 = orch.handle_message(conversation_id=cid, text="Aaj match kaun jeeta?")
    assert "AWB-OFF" in r1[0]
    assert server.write_requests == []
    assert state.get_conversation(cid).final_outcome == "REDIRECTED"

    # Customer then proceeds normally
    orch.handle_message(conversation_id=cid, text="Parso subah theek hai")
    orch.handle_message(conversation_id=cid, text="Haan sahi hai")
    assert state.get_conversation(cid).final_outcome == "REATTEMPT_SCHEDULED"


def test_no_reply_sends_exactly_one_reminder_then_escalates() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-NR", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    orch, state, _, _ = _build_env(server)

    cid, _ = orch.start_conversation(awb="AWB-NR", tms_api_key="eval-key-nr")
    r1 = orch.send_reminder(conversation_id=cid)
    assert len(r1) == 1
    assert state.get_conversation(cid).reminder_count == 1

    # Second call sends NOTHING and marks NO_REPLY / NEEDS_HUMAN_REVIEW
    r2 = orch.send_reminder(conversation_id=cid)
    assert r2 == []
    conv = state.get_conversation(cid)
    assert conv.stage == "NEEDS_HUMAN_REVIEW"
    assert conv.final_outcome == "NO_REPLY"
    assert conv.reminder_count == 1


def test_tms_write_failure_flags_needs_human_review_without_lying() -> None:
    server = FakeTmsServer(fail_writes=True)
    server.seed_ndr("AWB-FAIL", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    orch, state, _, _ = _build_env(server)

    cid, _ = orch.start_conversation(awb="AWB-FAIL", tms_api_key="eval-key-fail")
    orch.handle_message(conversation_id=cid, text="Tomorrow evening please")
    r_confirm = orch.handle_message(conversation_id=cid, text="Yes, correct")
    assert "could not confirm" in r_confirm[0].lower()
    assert "done!" not in r_confirm[0].lower()
    conv = state.get_conversation(cid)
    assert conv.final_outcome == "NEEDS_HUMAN_REVIEW"


def test_conversation_resumes_across_restart_from_persistent_db(tmp_path: Path) -> None:
    db_file = tmp_path / "restart_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    server = FakeTmsServer()
    server.seed_ndr("AWB-RST", "CUSTOMER_NOT_REACHABLE", preferred_language="en")

    # Process 1: start conversation and collect details (before confirmation)
    orch1, state1, engine1, fernet_key = _build_env(server, db_url=db_url)
    cid, _ = orch1.start_conversation(awb="AWB-RST", tms_api_key="eval-key-rst")
    orch1.handle_message(conversation_id=cid, text="Tomorrow afternoon works")
    state1.session.close()
    engine1.dispose()

    # Process 2: brand new engine, session, vault, and orchestrator instance!
    orch2, state2, engine2, _ = _build_env(server, db_url=db_url, fernet_key=fernet_key)
    r_done = orch2.handle_message(conversation_id=cid, text="Yes, correct")
    assert "scheduled" in r_done[0].lower()
    assert server.shipments["AWB-RST"]["next_attempt"] == {
        "date": "2026-12-22",
        "slot": "afternoon",
    }
    assert state2.get_conversation(cid).final_outcome == "REATTEMPT_SCHEDULED"
    state2.session.close()
    engine2.dispose()
