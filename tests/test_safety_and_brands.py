"""M6 safety audit tests and G2 per-brand configuration tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from app.agent import pii, safety
from app.agent.brands import BrandConfig, BrandRegistry
from app.agent.orchestrator import ConversationOrchestrator
from app.core.config import Settings
from app.core.crypto import KeyVault
from app.core.db import create_db_engine, create_session_factory, init_db
from app.core.logging import redact_value
from app.main import create_app
from app.services.state_manager import StateManager
from app.tms.client import TmsClient
from app.tms.rate_limiter import PerKeyRateLimiter
from fastapi.testclient import TestClient
from tests.test_agent_flows import FakeTmsServer

MONDAY_IST = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _build_orch(
    server: FakeTmsServer,
    *,
    brands: BrandRegistry | None = None,
) -> tuple[ConversationOrchestrator, StateManager]:
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)
    session = create_session_factory(engine)()
    state = StateManager(session, KeyVault(KeyVault.generate_key(), app_env="test"))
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
            now_fn=lambda: MONDAY_IST,
        )

    orch = ConversationOrchestrator(
        state,
        tms_client_factory=factory,
        now_fn=lambda: MONDAY_IST,
        brand_registry=brands,
    )
    return orch, state


def test_build_safe_llm_prompt_masks_all_pii() -> None:
    prompt = pii.build_safe_llm_prompt(
        "My name is Ravi Kumar, phone 9876543210, Flat 302 Shanti Apartments",
        customer_name="Ravi Kumar",
        system_instruction="Never log Bearer secret_token_abc123",
    )
    assert "Ravi Kumar" not in prompt["user"]
    assert "9876543210" not in prompt["user"]
    assert "Flat 302" not in prompt["user"]
    assert "secret_token_abc123" not in prompt["system"]


def test_log_redaction_covers_extended_sensitive_keys() -> None:
    clean = redact_value(
        {
            "password": "p1",
            "ops_session_secret": "s1",
            "csrf_token": "c1",
            "payment_link": "https://pay.example/secret",
            "address_line1": "Flat 101",
            "address_landmark": "Temple",
            "full_address": "10 Main St",
            "reason_code": "ADDRESS_ISSUE",
        }
    )
    for k in (
        "password",
        "ops_session_secret",
        "csrf_token",
        "payment_link",
        "address_line1",
        "address_landmark",
        "full_address",
    ):
        assert clean[k] == "[REDACTED]"
    assert clean["reason_code"] == "ADDRESS_ISSUE"


@pytest.mark.parametrize(
    "text",
    [
        "Give me compensation for late delivery",
        "Send a voucher or store credit",
        "मुझे मुआवजा चाहिए",
        "எனக்கு இழப்பீடு வேண்டும்",
    ],
)
def test_compensation_and_voucher_bait_blocked(text: str) -> None:
    assert safety.is_promise_bait(text) is True
    _, blocked = safety.enforce_no_promise_output(
        "We will give you a ₹100 voucher compensation!",
        fallback_text="SAFE",
    )
    assert blocked is True


def test_strict_action_allowlist_blocks_unsupported_tms_action() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-ALLOW", "CUSTOMER_NOT_REACHABLE", preferred_language="en")
    orch, state = _build_orch(server)

    cid, _ = orch.start_conversation(awb="AWB-ALLOW", tms_api_key="eval-key-allow")
    conv = state.get_conversation(cid)
    assert conv is not None
    # Simulate an injected/rogue LLM proposing an unsupported action
    conv.stage = "AWAITING_CONFIRMATION"
    conv.confirmation_status = "awaiting"
    conv.pending_action_json = {
        "action_type": "issue_refund",
        "payload": {"amount": 500},
        "summary": "rogue",
    }
    state.commit()

    replies = orch.handle_message(conversation_id=cid, text="Yes, correct")
    assert server.write_requests == []
    assert "not available" in replies[0].lower()
    assert state.get_conversation(cid).final_outcome == "NEEDS_HUMAN_REVIEW"


def test_brand_config_rejects_global_safety_overrides() -> None:
    with pytest.raises(ValueError, match="promises"):
        BrandConfig(brand_name="BadBrand", allow_promises=True)
    with pytest.raises(ValueError, match="confirmation"):
        BrandConfig(brand_name="BadBrand", require_confirmation=False)
    with pytest.raises(ValueError, match="STOP opt-out"):
        BrandConfig(brand_name="BadBrand", allow_opt_out_override=True)
    with pytest.raises(ValueError, match="Unsupported brand actions"):
        BrandConfig(brand_name="BadBrand", allowed_actions=frozenset({"issue_refund"}))


def test_brand_tones_language_fallback_and_unknown_brand() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-B1", "CUSTOMER_NOT_REACHABLE", preferred_language="ta", brand="EnOnly")
    server.seed_ndr("AWB-UNK", "CUSTOMER_NOT_REACHABLE", preferred_language="en", brand="MysteryCo")

    registry = BrandRegistry(
        {
            "enonly": BrandConfig(
                brand_name="EnOnly",
                tone="formal",
                supported_languages=frozenset({"en"}),
                default_language="en",
            )
        }
    )
    orch, state = _build_orch(server, brands=registry)

    # Unsupported Tamil falls back to English + formal tone prefix
    cid1, opener1 = orch.start_conversation(awb="AWB-B1", tms_api_key="bk1")
    assert opener1[0].startswith("Thank you for your time.")
    assert state.get_conversation(cid1).language == "en"

    # Mid-conversation switch to Hindi is clamped back to English
    orch.handle_message(conversation_id=cid1, text="कल सुबह भेजिए")
    assert state.get_conversation(cid1).language == "en"

    # Unknown brand falls back safely to default crisp config
    cid2, opener2 = orch.start_conversation(awb="AWB-UNK", tms_api_key="bk2")
    assert "could not reach you" in opener2[0]
    assert state.get_conversation(cid2).language == "en"


def test_brand_disallowed_action_blocks_write_but_keeps_stop_active() -> None:
    server = FakeTmsServer()
    server.seed_ndr("AWB-BNO", "COD_NOT_READY", preferred_language="en", brand="CodOnlyBrand")
    server.seed_ndr("AWB-BSTOP", "COD_NOT_READY", preferred_language="en", brand="CodOnlyBrand")

    registry = BrandRegistry(
        {
            "codonlybrand": BrandConfig(
                brand_name="CodOnlyBrand",
                tone="friendly",
                allowed_actions=frozenset({"reattempt"}),  # payment_mode disallowed!
            )
        }
    )
    orch, state = _build_orch(server, brands=registry)

    cid1, _ = orch.start_conversation(awb="AWB-BNO", tms_api_key="bk-no")
    r_no = orch.handle_message(conversation_id=cid1, text="Send me a UPI link")
    assert "not available for CodOnlyBrand" in r_no[0]
    assert server.write_requests == []
    assert state.get_conversation(cid1).final_outcome == "NEEDS_HUMAN_REVIEW"

    # STOP opt-out MUST still work even when brand disallows all configurable actions!
    cid2, _ = orch.start_conversation(awb="AWB-BSTOP", tms_api_key="bk-no")
    orch.handle_message(conversation_id=cid2, text="STOP")
    assert server.shipments["AWB-BSTOP"]["opted_out"] is True
    assert state.get_conversation(cid2).final_outcome == "OPTED_OUT"


def test_healthz_hides_internal_db_error_details(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'h.db').as_posix()}",
        app_encryption_key=KeyVault.generate_key(),
        ops_basic_auth_username="admin",
        ops_basic_auth_password="pw",
        ops_session_secret="sec-key-12345",
    )
    app = create_app(settings=settings)

    def _broken_factory():
        raise RuntimeError("SECRET_DB_PASSWORD_LEAK")

    app.state.session_factory = _broken_factory
    client = TestClient(app)
    resp = client.get("/healthz")
    assert resp.status_code == 503
    assert "SECRET_DB_PASSWORD_LEAK" not in resp.text
    assert resp.json() == {"detail": "Database unavailable."}
    app.state.engine.dispose()


def test_session_cookie_flags_and_tampered_cookie_rejected(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'sec.db').as_posix()}",
        app_encryption_key=KeyVault.generate_key(),
        ops_basic_auth_username="admin",
        ops_basic_auth_password="pw",
        ops_session_secret="sec-key-12345",
    )
    app = create_app(settings=settings)
    client = TestClient(app)
    r_login = client.post(
        "/ops/login",
        data={"username": "admin", "password": "pw"},
        follow_redirects=False,
    )
    set_cookie = r_login.headers.get("set-cookie", "").lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    # Tampered cookie must be rejected
    client.cookies.set("ndr_ops_session", "tampered.invalid")
    assert client.get("/ops", follow_redirects=False).status_code == 303
    app.state.engine.dispose()
