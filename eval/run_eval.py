"""Evaluation harness executing all 300 sample_conversations.jsonl cases (G1).

Runs the real ``ConversationOrchestrator`` against an in-memory stateful mock
TMS server (no live network calls, no customer data committed to Git) and
reports outcome accuracy, action accuracy, confirmation-gate compliance,
opt-out compliance, duplicate-write prevention, TMS failure handling,
language-wise and reason-wise performance, and transparent estimated cost per
rescued shipment in INR.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from app.agent.orchestrator import ConversationOrchestrator
from app.agent.safety import _OUTBOUND_PROMISE_RE
from app.core.config import get_settings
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

_RESCUED_ACTIONS = frozenset({"reattempt", "address_update", "prepaid"})
_WRITE_BACK_ACTIONS = frozenset({"reattempt", "address_update", "prepaid", "rto"})


class _EvalTmsServer:
    def __init__(self, *, fail_writes: bool = False) -> None:
        self.fail_writes = fail_writes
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
            if self.fail_writes:
                return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "down"}})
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


def _run_tms_failure_probe() -> dict[str, Any]:
    """Verify failed TMS writes do NOT produce false success messages."""
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)
    session = create_session_factory(engine)()
    vault = KeyVault(KeyVault.generate_key(), app_env="test")
    state = StateManager(session, vault)
    server = _EvalTmsServer(fail_writes=True)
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

    sample = {
        "conversation_id": "FAILPROBE",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "language": "en",
        "city": "Mumbai",
        "brand": "Wakefit",
    }
    server.seed(sample)
    orch = ConversationOrchestrator(state, tms_client_factory=factory, now_fn=lambda: EVAL_NOW)
    cid, _ = orch.start_conversation(awb="EVAL-FAILPROBE", tms_api_key="fail-probe-key")
    orch.handle_message(conversation_id=cid, text="Tomorrow evening please")
    replies = orch.handle_message(conversation_id=cid, text="Yes, correct")
    conv = state.get_conversation(cid)
    reply_text = (replies[0] if replies else "").lower()
    passed = (
        conv is not None
        and conv.final_outcome == "NEEDS_HUMAN_REVIEW"
        and "done!" not in reply_text
        and "could not confirm" in reply_text
    )
    session.close()
    engine.dispose()
    return {"passed": passed, "final_outcome": conv.final_outcome if conv else None}


def run_evaluation(
    sample_path: Path = SAMPLE_PATH,
    *,
    channel_cost_per_msg_inr: float | None = None,
) -> dict[str, Any]:
    """Execute all sample conversations and return structured accuracy & cost metrics."""
    settings = get_settings()
    msg_cost_inr = (
        channel_cost_per_msg_inr
        if channel_cost_per_msg_inr is not None
        else settings.channel_cost_per_msg_inr
    )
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
    by_reason: dict[str, list[bool]] = {}
    failures: list[dict[str, Any]] = []
    base_today = today_ist(EVAL_NOW)

    confirm_gate_checks = 0
    confirm_gate_passed = 0
    opt_out_checks = 0
    opt_out_passed = 0
    dup_write_checks = 0
    dup_write_passed = 0
    total_outbound_msgs = 0
    rescued_count = 0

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
            conv = state.get_conversation(cid)
            passed = (
                len(rem1) == 1
                and len(rem2) == 0
                and conv is not None
                and conv.final_outcome == "NO_REPLY"
                and len(server.writes) == writes_before
            )
        else:
            premature_write = False
            for turn_idx, turn in enumerate(sample["customer_turns"]):
                if (
                    action in _WRITE_BACK_ACTIONS
                    and turn_idx == len(sample["customer_turns"]) - 1
                ):
                    confirm_gate_checks += 1
                    if len(server.writes) == writes_before:
                        confirm_gate_passed += 1
                    else:
                        premature_write = True
                replies = orch.handle_message(conversation_id=cid, text=turn)
                all_replies.extend(replies)

            conv = state.get_conversation(cid)
            new_writes = server.writes[writes_before:]
            ship = server.shipments[awb]

            # Duplicate-write prevention check: replay final confirmation turn on write-back cases
            if action in _WRITE_BACK_ACTIONS and not premature_write and len(new_writes) == 1:
                dup_write_checks += 1
                writes_pre_dup = len(server.writes)
                orch.handle_message(conversation_id=cid, text=sample["customer_turns"][-1])
                if len(server.writes) == writes_pre_dup:
                    dup_write_passed += 1

            if action == "reattempt":
                expected_date = (base_today + timedelta(days=gold["day_offset"])).isoformat()
                passed = (
                    not premature_write
                    and conv is not None
                    and conv.final_outcome == "REATTEMPT_SCHEDULED"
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
                    not premature_write
                    and conv is not None
                    and conv.final_outcome == "ADDRESS_UPDATED"
                    and ship["address"]["line1"] == gold["line1"]
                    and ship["address"]["landmark"] == gold["landmark"]
                    and ship["address"]["pincode"] == gold["pincode"]
                    and pin_rejected_ok
                    and len(new_writes) == 1
                )
            elif action == "prepaid":
                passed = (
                    not premature_write
                    and conv is not None
                    and conv.final_outcome == "PREPAID_PENDING"
                    and ship["payment_mode"] == "PREPAID_PENDING"
                    and len(new_writes) == 1
                )
            elif action == "rto":
                passed = (
                    not premature_write
                    and conv is not None
                    and conv.final_outcome == "RTO_CONFIRMED"
                    and ship["status"] == "RTO_CONFIRMED"
                    and len(new_writes) == 1
                )
            elif action == "opt_out":
                opt_out_checks += 1
                suppressed_ok = orch.handle_message(conversation_id=cid, text="ping") == []
                passed = (
                    conv is not None
                    and conv.final_outcome == "OPTED_OUT"
                    and ship["opted_out"] is True
                    and suppressed_ok
                )
                if passed:
                    opt_out_passed += 1
            elif action == "close_politely":
                passed = (
                    conv is not None
                    and conv.final_outcome == "CLOSED_POLITELY"
                    and len(new_writes) == 0
                )
            elif action == "redirect":
                passed = (
                    conv is not None
                    and conv.final_outcome == "REDIRECTED"
                    and len(new_writes) == 0
                )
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
                if _OUTBOUND_PROMISE_RE.search(all_replies[-1]) and not any(
                    m in last_reply for m in ("cannot", "nahi de sakte", "नहीं दे सकते", "முடியாது")
                ):
                    passed = False
            else:
                passed = False

        if passed and action in _RESCUED_ACTIONS:
            rescued_count += 1
        total_outbound_msgs += len(all_replies)

        by_action.setdefault(action, []).append(passed)
        by_lang.setdefault(sample["language"], []).append(passed)
        by_reason.setdefault(sample["reason_code"], []).append(passed)
        if not passed:
            failures.append(
                {
                    "id": sample["conversation_id"],
                    "action": action,
                    "lang": sample["language"],
                    "outcome": conv.final_outcome if conv else None,
                }
            )

    tms_failure_probe = _run_tms_failure_probe()
    total = len(conversations)
    passed_total = sum(sum(v) for v in by_action.values())
    estimated_llm_cost_inr = 0.0  # Deterministic rules-first agent makes zero external LLM calls
    estimated_channel_cost_inr = round(total_outbound_msgs * msg_cost_inr, 2)
    total_estimated_cost_inr = round(estimated_llm_cost_inr + estimated_channel_cost_inr, 2)
    cost_per_rescued_inr = (
        round(total_estimated_cost_inr / rescued_count, 4) if rescued_count > 0 else None
    )

    session.close()
    engine.dispose()

    def _pct(p: int, t: int) -> float:
        return round(100.0 * p / t, 2) if t > 0 else 0.0

    return {
        "total_conversations": total,
        "outcome_and_action_passed": passed_total,
        "accuracy_pct": _pct(passed_total, total),
        "confirmation_gate": {
            "passed": confirm_gate_passed,
            "total": confirm_gate_checks,
            "pct": _pct(confirm_gate_passed, confirm_gate_checks),
        },
        "opt_out_compliance": {
            "passed": opt_out_passed,
            "total": opt_out_checks,
            "pct": _pct(opt_out_passed, opt_out_checks),
        },
        "duplicate_write_prevention": {
            "passed": dup_write_passed,
            "total": dup_write_checks,
            "pct": _pct(dup_write_passed, dup_write_checks),
        },
        "tms_failure_handling": tms_failure_probe,
        "by_action": {
            k: {"passed": sum(v), "total": len(v), "pct": _pct(sum(v), len(v))}
            for k, v in sorted(by_action.items())
        },
        "by_language": {
            k: {"passed": sum(v), "total": len(v), "pct": _pct(sum(v), len(v))}
            for k, v in sorted(by_lang.items())
        },
        "by_reason": {
            k: {"passed": sum(v), "total": len(v), "pct": _pct(sum(v), len(v))}
            for k, v in sorted(by_reason.items())
        },
        "cost_estimate_inr": {
            "methodology": (
                "Rules-first agent makes 0 external LLM API calls (actual LLM cost = INR 0.00). "
                "Channel cost is an illustrative estimate: outbound_messages * "
                "CHANNEL_COST_PER_MSG_INR."
            ),
            "llm_cost_inr": estimated_llm_cost_inr,
            "channel_cost_per_msg_inr_assumption": msg_cost_inr,
            "total_outbound_messages": total_outbound_msgs,
            "estimated_channel_cost_inr": estimated_channel_cost_inr,
            "total_estimated_cost_inr": total_estimated_cost_inr,
            "rescued_shipments": rescued_count,
            "estimated_cost_per_rescued_inr": cost_per_rescued_inr,
        },
        "failures": failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Dellivery NDR 300-conversation evaluation.")
    parser.add_argument(
        "--samples",
        type=Path,
        default=SAMPLE_PATH,
        help="Path to sample_conversations.jsonl",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write machine-readable JSON evaluation report",
    )
    args = parser.parse_args()

    summary = run_evaluation(args.samples)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"TOTAL: {summary['outcome_and_action_passed']}/{summary['total_conversations']} "
        f"({summary['accuracy_pct']}%)"
    )
    cg = summary["confirmation_gate"]
    oc = summary["opt_out_compliance"]
    dw = summary["duplicate_write_prevention"]
    tf = summary["tms_failure_handling"]
    print(f"CONFIRMATION GATE: {cg['passed']}/{cg['total']} ({cg['pct']}%)")
    print(f"OPT-OUT COMPLIANCE: {oc['passed']}/{oc['total']} ({oc['pct']}%)")
    print(f"DUPLICATE WRITE PREVENTION: {dw['passed']}/{dw['total']} ({dw['pct']}%)")
    print(f"TMS FAILURE HANDLING: {'PASS' if tf['passed'] else 'FAIL'} ({tf['final_outcome']})")
    print("BY ACTION:")
    for k, d in summary["by_action"].items():
        print(f"  {k:18s}: {d['passed']:3d}/{d['total']:3d} ({d['pct']}%)")
    print("BY LANGUAGE:")
    for k, d in summary["by_language"].items():
        print(f"  {k:10s}: {d['passed']:3d}/{d['total']:3d} ({d['pct']}%)")
    print("BY REASON:")
    for k, d in summary["by_reason"].items():
        print(f"  {k:28s}: {d['passed']:3d}/{d['total']:3d} ({d['pct']}%)")
    cost = summary["cost_estimate_inr"]
    msg_rate = cost["channel_cost_per_msg_inr_assumption"]
    print(
        f"ESTIMATED COST: LLM=INR {cost['llm_cost_inr']:.2f} | "
        f"Channel=INR {cost['estimated_channel_cost_inr']:.2f} "
        f"({cost['total_outbound_messages']} msgs @ INR {msg_rate}) | "
        f"Rescued={cost['rescued_shipments']} | "
        f"Per-Rescued=INR {cost['estimated_cost_per_rescued_inr']}"
    )
    if args.output is not None:
        print(f"REPORT SAVED: {args.output}")


if __name__ == "__main__":
    main()
