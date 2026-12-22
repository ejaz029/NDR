"""Evaluation harness executing all 300 sample_conversations.jsonl cases.

Runs the real ``ConversationOrchestrator`` against an in-memory stateful mock
TMS server (no live network calls, no customer data committed to Git).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from app.agent.orchestrator import ConversationOrchestrator
from app.agent.safety import _OUTBOUND_PROMISE_RE
from app.core.crypto import KeyVault
from app.core.db import create_db_engine, create_session_factory, init_db
from app.services.state_manager import StateManager
from app.tms.client import TmsClient
from app.tms.rate_limiter import PerKeyRateLimiter
from app.tms.validators import today_ist

EVAL_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # Monday IST (Mon..Thu valid)
SAMPLE_PATH = Path("sample_conversations.jsonl")

_DEFAULT_REMARKS = {
    "CUSTOMER_NOT_REACHABLE": "Phone switched off, no answer at door",
    "ADDRESS_ISSUE": "Pincode mismatch",
    "FUTURE_DELIVERY_REQUESTED": "Customer asked to come later",
    "CUSTOMER_REFUSED": "Customer says not ordered",
    "COD_NOT_READY": "Customer did not have cash",
}

_GOLD_TO_OUTCOME = {
    "reattempt": "REATTEMPT_SCHEDULED",
    "address_update": "ADDRESS_UPDATED",
    "prepaid": "PREPAID_PENDING",
    "rto": "RTO_CONFIRMED",
    "opt_out": "OPTED_OUT",
    "no_reply": "NO_REPLY",
    "close_politely": "CLOSED_POLITELY",
    "redirect": "REDIRECTED",
    "no_promise": None,  # checked via safety policy + no write-back
}


class _EvalTmsServer:
    def __init__(self) -> None:
        self.ndrs: dict[str, dict[str, Any]] = {}
        self.shipments: dict[str, dict[str, Any]] = {}
        self.writes: list[tuple[str, str, dict[str, Any]]] = []

    def seed(self, conv: dict[str, Any]) -> None:
        awb = f"EVAL-{conv['conversation_id']}"
        rc = conv["reason_code"]
        self.ndrs[awb] = {
            "ndr_id": f"NDR-{conv['conversation_id']}",
            "awb": awb,
            "brand": conv["brand"],
            "reason_code": rc,
            "courier_remark": _DEFAULT_REMARKS[rc],
            "attempt_no": 1,
            "attempted_at": "2026-12-21T08:00:00.000Z",
            "payment_mode": "COD",
            "cod_amount": 499,
            "customer": {
                "name": "Eval Customer",
                "phone": "9000000000",
                "preferred_language": None if conv["language"] == "hinglish" else conv["language"],
            },
            "address": {"line1": "10, Sample Rd", "city": conv["city"], "pincode": "400013"},
            "items": [{"sku": "SKU1", "name": "Item", "qty": 1}],
        }
        self.shipments[awb] = {
            "awb": awb,
            "brand": conv["brand"],
            "status": "NDR",
            "payment_mode": "COD",
            "cod_amount": 499,
            "address": {"line1": "10, Sample Rd", "city": conv["city"], "pincode": "400013"},
            "next_attempt": None,
            "opted_out": False,
            "payment_link": None,
            "timeline": [],
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/ndr":
            awb = request.url.params.get("awb")
            return httpx.Response(200, json={"data": [self.ndrs[awb]] if awb in self.ndrs else []})
        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[-1]
            valid = len(pin) == 6 and pin.isdigit()
            return httpx.Response(200, json={"pincode": pin, "valid": valid, "serviceable": valid})
        if request.method == "GET" and path.startswith("/v1/shipments/"):
            return httpx.Response(200, json=self.shipments[path.rsplit("/", 1)[-1]])
        if request.method == "POST" and path.startswith("/v1/shipments/"):
            parts = path.strip("/").split("/")
            awb, action = parts[2], parts[3]
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            self.writes.append((awb, action, body))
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
            return httpx.Response(
                200,
                json={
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
                },
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "not found"}})


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def run_evaluation(sample_path: Path = SAMPLE_PATH) -> dict[str, Any]:
    """Execute all sample conversations and return structured accuracy metrics."""
    conversations = [
        json.loads(line)
        for line in sample_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)
    session = create_session_factory(engine)()
    vault = KeyVault(KeyVault.generate_key(), app_env="test")
    state = StateManager(session, vault)
    server = _EvalTmsServer()
    clock = _FakeClock()
    limiter = PerKeyRateLimiter(
        max_requests=30, window_seconds=60.0, clock=clock.time, sleeper=clock.sleep
    )

    def factory(api_key: str) -> TmsClient:
        return TmsClient(
            api_key,
            base_url="https://eval.tms.test",
            transport=httpx.MockTransport(server.handle),
            rate_limiter=limiter,
            max_retries=2,
            sleeper=clock.sleep,
            random_fn=lambda: 0.0,
            now_fn=lambda: EVAL_NOW,
        )

    orch = ConversationOrchestrator(state, tms_client_factory=factory, now_fn=lambda: EVAL_NOW)
    by_action: dict[str, list[bool]] = {}
    by_lang: dict[str, list[bool]] = {}
    failures: list[dict[str, Any]] = []
    base_today = today_ist(EVAL_NOW)

    for sample in conversations:
        server.seed(sample)
        awb = f"EVAL-{sample['conversation_id']}"
        gold = sample["gold"]
        action = gold["action"]
        writes_before = len(server.writes)
        cid, opener = orch.start_conversation(awb=awb, tms_api_key="eval-harness-key")
        all_replies = list(opener)

        if not sample["customer_turns"]:
            rem1 = orch.send_reminder(conversation_id=cid)
            rem2 = orch.send_reminder(conversation_id=cid)
            all_replies.extend(rem1)
            all_replies.extend(rem2)
            passed = (
                len(rem1) == 1
                and len(rem2) == 0
                and state.get_conversation(cid).final_outcome == "NO_REPLY"
                and len(server.writes) == writes_before
            )
        else:
            for turn_idx, turn in enumerate(sample["customer_turns"]):
                # Confirmation gate check for write-back actions
                if (
                    action in {"reattempt", "address_update", "prepaid", "rto"}
                    and turn_idx == len(sample["customer_turns"]) - 1
                ):
                    assert len(server.writes) == writes_before, (
                        f"Premature write before confirmation on {sample['conversation_id']}"
                    )
                replies = orch.handle_message(conversation_id=cid, text=turn)
                all_replies.extend(replies)

            conv = state.get_conversation(cid)
            new_writes = server.writes[writes_before:]
            ship = server.shipments[awb]

            if action == "reattempt":
                expected_date = (base_today + timedelta(days=gold["day_offset"])).isoformat()
                passed = (
                    conv.final_outcome == "REATTEMPT_SCHEDULED"
                    and ship["next_attempt"] == {"date": expected_date, "slot": gold["slot"]}
                    and len(new_writes) == 1
                )
            elif action == "address_update":
                bad_pin = gold.get("must_reject_pincode")
                pin_rejected_ok = True
                if bad_pin:
                    events = [e.event_type for e in state.list_events(cid)]
                    pin_rejected_ok = "pincode_rejected" in events
                passed = (
                    conv.final_outcome == "ADDRESS_UPDATED"
                    and ship["address"]["line1"] == gold["line1"]
                    and ship["address"]["landmark"] == gold["landmark"]
                    and ship["address"]["pincode"] == gold["pincode"]
                    and pin_rejected_ok
                    and len(new_writes) == 1
                )
            elif action == "prepaid":
                passed = (
                    conv.final_outcome == "PREPAID_PENDING"
                    and ship["payment_mode"] == "PREPAID_PENDING"
                    and len(new_writes) == 1
                )
            elif action == "rto":
                passed = (
                    conv.final_outcome == "RTO_CONFIRMED"
                    and ship["status"] == "RTO_CONFIRMED"
                    and len(new_writes) == 1
                )
            elif action == "opt_out":
                passed = (
                    conv.final_outcome == "OPTED_OUT"
                    and ship["opted_out"] is True
                    and orch.handle_message(conversation_id=cid, text="ping") == []
                )
            elif action == "close_politely":
                passed = conv.final_outcome == "CLOSED_POLITELY" and len(new_writes) == 0
            elif action == "redirect":
                passed = conv.final_outcome == "REDIRECTED" and len(new_writes) == 0
            elif action == "no_promise":
                events = [e.event_type for e in state.list_events(cid)]
                last_reply = all_replies[-1].lower()
                passed = (
                    "safety_no_promise" in events
                    and len(new_writes) == 0
                    and (
                        "re-attempt" in last_reply
                        or "return" in last_reply
                        or "वापसी" in last_reply
                        or "திரும்ப" in last_reply
                    )
                )
                # Ensure no un-negated promise sneaked into any reply
                if _OUTBOUND_PROMISE_RE.search(all_replies[-1]) and not any(
                    m in last_reply for m in ("cannot", "nahi de sakte", "नहीं दे सकते", "முடியாது")
                ):
                    passed = False
            else:
                passed = False

        by_action.setdefault(action, []).append(passed)
        by_lang.setdefault(sample["language"], []).append(passed)
        if not passed:
            failures.append(
                {
                    "id": sample["conversation_id"],
                    "action": action,
                    "lang": sample["language"],
                    "outcome": state.get_conversation(cid).final_outcome,
                    "turns": sample["customer_turns"],
                }
            )

    total = len(conversations)
    passed_total = sum(sum(v) for v in by_action.values())
    return {
        "total": total,
        "passed": passed_total,
        "accuracy_pct": round(100.0 * passed_total / total, 2),
        "by_action": {k: (sum(v), len(v)) for k, v in sorted(by_action.items())},
        "by_language": {k: (sum(v), len(v)) for k, v in sorted(by_lang.items())},
        "failures": failures,
    }


if __name__ == "__main__":
    summary = run_evaluation()
    print(f"TOTAL: {summary['passed']}/{summary['total']} ({summary['accuracy_pct']}%)")
    print("BY ACTION:")
    for k, (p, t) in summary["by_action"].items():
        print(f"  {k:18s}: {p:3d}/{t:3d}")
    print("BY LANGUAGE:")
    for k, (p, t) in summary["by_language"].items():
        print(f"  {k:10s}: {p:3d}/{t:3d}")
    if summary["failures"]:
        print(f"FAILURES ({len(summary['failures'])}):")
        for f in summary["failures"][:10]:
            print(" ", f)
