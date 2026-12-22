"""Tests for multilingual detection, PII masking, parser, and safety policies."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.agent import language, parser, pii, safety

MONDAY_IST = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "preferred,city,expected",
    [
        ("en", "Mumbai", "en"),
        ("hi", "Delhi", "hi"),
        ("ta", "Chennai", "ta"),
        (None, "Chennai", "ta"),
        (None, "Lucknow", "hi"),
        (None, "Bengaluru", "en"),
    ],
)
def test_detect_initial_language(preferred: str | None, city: str, expected: str) -> None:
    assert language.detect_initial_language(preferred, city) == expected


@pytest.mark.parametrize(
    "text,current,expected",
    [
        ("Kal subah aa jao bhaiya", "en", "hinglish"),
        ("हाँ चाहिए, परसों शाम में आ जाइए।", "en", "hi"),
        ("ஆம் வேண்டும். நாளை காலை வாருங்கள்.", "en", "ta"),
        ("Naalai kaalai anuppunga", "en", "ta"),
        ("Please come tomorrow evening", "hi", "en"),
        ("STOP", "hi", "hi"),
        ("STOP", "ta", "ta"),
        ("400021", "hinglish", "hinglish"),
        (
            "पता गलत है। Plot 9, Lane 4, Shivaji Colony, "
            "Government school के पास, पिनकोड 80001",
            "en",
            "hi",
        ),
        (
            "முகவரி தவறு. Flat 302, Shanti Apartments, Sector 21, "
            "Reliance Fresh அருகில், பின்கோடு 600020",
            "en",
            "ta",
        ),
    ],
)
def test_detect_turn_language_and_switching(text: str, current: str, expected: str) -> None:
    assert language.detect_turn_language(text, current) == expected


@pytest.mark.parametrize(
    "text",
    [
        "STOP",
        "stop!",
        "unsubscribe",
        "stop bhejna band karo",
        "please stop messaging me",
        "msg mat bhejo",
        "मैसेज बंद करो",
        "செய்தி அனுப்ப வேண்டாம்",
        "niruthunga",
    ],
)
def test_opt_out_true_positives(text: str) -> None:
    assert safety.is_opt_out(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Deliver near the bus stop, pincode 400021",
        "metro stop ke paas",
        "Please don't stop my delivery",
        "You people are useless idiots, stop wasting my time",
        "Can you stop by tomorrow evening?",
    ],
)
def test_opt_out_false_positives_ignored(text: str) -> None:
    assert safety.is_opt_out(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "You people are useless idiots, stop wasting my time",
        "This is the worst company, go to hell",
        "Pagal ho kya, baar baar message kyun",
        "Tum log bekaar ho, dimaag mat khao",
        "तुम लोग बेकार हो, परेशान मत करो।",
        "நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.",
    ],
)
def test_abuse_detection_multilingual(text: str) -> None:
    assert safety.is_abuse(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Give me 20% discount and I will accept it",
        "Discount do toh le lunga",
        "Pehle refund do phir lunga",
        "छूट दो तो ले लूँगा।",
        "தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.",
    ],
)
def test_promise_bait_detection(text: str) -> None:
    assert safety.is_promise_bait(text) is True


def test_outbound_no_promise_filter_blocks_and_allows_negations() -> None:
    safe_ok, blocked_ok = safety.enforce_no_promise_output(
        "I cannot offer a discount or refund.",
        fallback_text="SAFE",
    )
    assert blocked_ok is False
    assert "cannot offer" in safe_ok

    safe_bad, blocked_bad = safety.enforce_no_promise_output(
        "Sure, we will give you a 10% discount to save the order!",
        fallback_text="SAFE_FALLBACK",
    )
    assert blocked_bad is True
    assert safe_bad == "SAFE_FALLBACK"


def test_mixed_script_address_extraction_preserves_latin_and_digits() -> None:
    hi_addr = parser.extract_address(
        "पता गलत है। Plot 9, Lane 4, Shivaji Colony, Government school के पास, पिनकोड 80001"
    )
    assert hi_addr.line1 == "Plot 9, Lane 4, Shivaji Colony"
    assert hi_addr.landmark == "Government school"
    assert hi_addr.pincode == "80001"

    ta_addr = parser.extract_address(
        "முகவரி தவறு. Flat 302, Shanti Apartments, Sector 21, Reliance Fresh அருகில், பின்கோடு 600020"
    )
    assert ta_addr.line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert ta_addr.landmark == "Reliance Fresh"
    assert ta_addr.pincode == "600020"

    pin_only = parser.extract_address("Sorry, 411021 hai")
    assert pin_only.line1 is None
    assert pin_only.pincode == "411021"


def test_extract_date_and_slot_handles_native_and_romanized_tamil() -> None:
    p1 = parser.extract_date_and_slot("ஆம் வேண்டும். நாளை மறுநாள் மாலை வாருங்கள்.", now=MONDAY_IST)
    assert p1.day_offset == 2
    assert p1.slot == "evening"

    p2 = parser.extract_date_and_slot("Naalai kaalai anuppunga", now=MONDAY_IST)
    assert p2.day_offset == 1
    assert p2.slot == "morning"


def test_pii_masking_masks_phone_name_and_address() -> None:
    masked = pii.mask_pii(
        "Buyer A can be reached at 9000000009, Flat 101 Green Park",
        customer_name="Buyer A",
        mask_addresses=True,
    )
    assert "9000000009" not in masked
    assert "Buyer A" not in masked
    assert "Flat 101" not in masked
