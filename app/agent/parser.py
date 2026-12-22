"""Deterministic rules-first extractors for customer responses.

Handles English, Hinglish, Hindi (Devanagari), and Tamil (native + Romanized),
including mixed-script addresses containing Latin street names, landmarks, and
ASCII digits inside Hindi or Tamil text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.tms.validators import today_ist

# Confirmation patterns
_CONFIRM_RE = re.compile(
    r"(?i)(?:^\s*(?:yes|yep|yeah|yup|ok|okay|sure|confirm|confirmed|correct|right|proceed|"
    r"go\s+ahead|haan|ha|haa|sahi|theek|thik|bilkul|aam|sari)\b|"
    r"\byes[\s,]+correct\b|\bhaan[\s,]+sahi\b|\bsahi\s+hai\b|\btheek\s+hai\b|\baam[\s,]+sari\b|"
    r"(?:हाँ|हां|जी\s*हाँ|सही\s*है|ठीक\s*है|पुष्टि)|"
    r"(?:ஆம்|ஆமாம்|சரி|உறுதி))"
)
_REJECT_RE = re.compile(
    r"(?i)(?:\b(?:no|nope|wrong|change|modify|wait|incorrect|different|nahi|nahin|na|"
    r"galat|badlo|badalna|radd|mat|illai|thavaru|maathu|maathunga|vendam)\b|"
    r"(?:नहीं|गलत|बदल|बदलो|रद्द)|"
    r"(?:இல்லை|தவறு|மாற்று|வேண்டாம்))"
)
_AMBIGUOUS_CONFIRM_RE = re.compile(
    r"(?i)\b(?:maybe|hmm+|uh+|not\s+sure|let\s+me\s+check|baad\s+mein|dekhte\s+hain|"
    r"pata\s+nahi|later|confuse|confused)\b|^\s*\?+\s*$"
)

# Relative & explicit date extraction
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_DMY_DATE_RE = re.compile(r"\b(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{4})\b")

_DAY_OFFSET_2_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(?:day\s+after\s+tomorrow|parso|parson|naalai\s+marunaal|marunaal)\b"),
    re.compile(r"(?:परसों|परसो)"),
    re.compile(r"(?:நாளை\s*மறுநாள்)"),
)
_DAY_OFFSET_1_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(?:tomorrow|tmrw|kal|naalai|nalai)\b"),
    re.compile(r"(?:कल)"),
    re.compile(r"(?:நாளை)"),
)
_DAY_OFFSET_0_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(?:today|aaj|indru|inniku)\b"),
    re.compile(r"(?:आज)"),
    re.compile(r"(?:இன்று)"),
)

# Delivery slots
_SLOT_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    (
        "morning",
        (
            re.compile(r"(?i)\b(?:morning|subah|subha|kaalai|kalai|am)\b"),
            re.compile(r"(?:सुबह)"),
            re.compile(r"(?:காலை)"),
        ),
    ),
    (
        "afternoon",
        (
            re.compile(r"(?i)\b(?:afternoon|noon|dopahar|dopehar|mathiyam|madhiyam)\b"),
            re.compile(r"(?:दोपहर)"),
            re.compile(r"(?:மதியம்)"),
        ),
    ),
    (
        "evening",
        (
            re.compile(r"(?i)\b(?:evening|eve|shaam|sham|maalai|malai)\b"),
            re.compile(r"(?:शाम)"),
            re.compile(r"(?:மாலை)"),
        ),
    ),
)

# Pincode extraction (captures 4-7 digit candidates so 5-digit mistakes are rejected cleanly!)
_LABELED_PIN_RE = re.compile(
    r"(?i)(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)\s*[:\-]?\s*(\d{4,7})\b"
)
_STANDALONE_PIN_RE = re.compile(r"(?<!\d)(\d{4,7})(?!\d)")

# Address prefix stripping (preserve Latin street names & landmarks verbatim!)
_ADDRESS_INTRO_RE = re.compile(
    r"(?i)^(?:"
    r".*?\bfull\s+address\s*[:\-]\s*|"
    r".*?\baddress\s+is\s+wrong\.\s*(?:it\s+is\s+)?|"
    r".*?\bit\s+is\s+|"
    r".*?\bnew\s+address\s*[:\-]?\s*|"
    r".*?\baddress\s+galat\s+hai\.\s*|"
    r".*?\bghar\s+ka\s+number\s+missing\s+tha\.\s*|"
    r".*?(?:पता\s+गलत\s+है|पता\s+यह\s+है)[।.\s:]*|"
    r".*?(?:முகவரி\s+தவறு|முகவரி)[.\s:]*"
    r")"
)

_PIN_TAIL_RE = re.compile(
    r"(?i)[,\s]*(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)?\s*[:\-]?\s*\d{4,7}\s*(?:hai|है)?\s*[।.]?\s*$"
)

_LANDMARK_SPLIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Prefix marker: ", landmark <name>" or ", near <name>"
    re.compile(r"(?i)[,;\s]+(?:landmark|near|opp\.?|opposite|behind|next\s+to)\s*[:\-]?\s*(.+)$"),
    # Suffix marker (Hinglish / HI / TA): ", <name> ke paas" / "<name> के पास" / "<name> அருகில்"
    re.compile(
        r"(?i)[,;\s]+([^,;]+?)\s+(?:ke\s+paas|ke\s+pas|ke\s+samne|के\s*पास|के\s*सामने|அருகில்|பக்கத்தில்)\s*$"
    ),
)

# Prepaid intent
_PREPAID_RE = re.compile(
    r"(?i)(?:\b(?:online|prepaid|upi|gpay|phonepe|paytm|pay\s+now|pay\s+online|"
    r"payment\s+link|upi\s+link|card|net\s*banking)\b|"
    r"(?:ऑनलाइन|यूपीआई|भुगतान|पेमेंट\s*लिंक)|"
    r"(?:ஆன்லைன்|ஆன்லைனில்|செலுத்த|யூபிஐ))"
)

# Refusal / RTO intent
_NEVER_ORDERED_RE = re.compile(
    r"(?i)(?:\b(?:never\s+ordered|didn'?t\s+order|did\s+not\s+order|not\s+ordered|"
    r"maine\s+order\s+(?:hi\s+)?nahi\s+kiya|order\s+nahi\s+kiya)\b|"
    r"(?:ऑर्डर\s*नहीं\s*किया|मैंने\s*यह\s*ऑर्डर\s*नहीं\s*किया)|"
    r"(?:ஆர்டர்\s*செய்யவில்லை))"
)
_REFUSAL_RE = re.compile(
    r"(?i)(?:\b(?:don'?t\s+want|do\s+not\s+want|not\s+needed|return\s+it|send\s+it\s+back|"
    r"cancel\s+(?:it|order|my\s+order)|refuse|nahi\s+chahiye|nahin\s+chahiye|"
    r"wapas\s+le\s+jao|radd\s+karo|vendam|thiruppi\s+anuppunga|rattu\s+seyyunga)\b|"
    r"(?:नहीं\s*चाहिए|वापस\s*ले\s*जाइए|रद्द\s*कीजिए)|"
    r"(?:வேண்டாம்|திருப்பி\s*அனுப்புங்கள்|ரத்து\s*செய்யுங்கள்))"
)

_ADDRESS_HINT_RE = re.compile(
    r"(?i)(?:\b(?:address|flat|house|plot|bldg|sector|lane|nagar|colony|extension|"
    r"landmark|near|pincode|pin|ghar|galat|cross|marg|road|street)\b|"
    r"(?:पता|मकान|पिनकोड|पास)|"
    r"(?:முகவரி|பின்கோடு|அருகில்))"
)


@dataclass(slots=True)
class ParsedDateSlot:
    """Extracted delivery date (if found) and slot (if found)."""

    target_date: date | None = None
    day_offset: int | None = None
    slot: str | None = None
    raw_date_found: bool = False


@dataclass(slots=True)
class ParsedAddress:
    """Partially or completely extracted address fields."""

    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    city: str | None = None


def parse_confirmation(text: str) -> str | None:
    """Classify a confirmation turn as ``confirm``, ``reject``, ``ambiguous``, or ``None``."""
    cleaned = text.strip()
    if not cleaned:
        return None
    has_confirm = bool(_CONFIRM_RE.search(cleaned))
    has_reject = bool(_REJECT_RE.search(cleaned))
    if has_confirm and has_reject:
        return "ambiguous"
    if has_confirm:
        return "confirm"
    if has_reject:
        return "reject"
    if _AMBIGUOUS_CONFIRM_RE.search(cleaned):
        return "ambiguous"
    return None


def extract_date_and_slot(text: str, *, now: datetime | None = None) -> ParsedDateSlot:
    """Extract target date (IST-relative or explicit) and delivery slot."""
    result = ParsedDateSlot()
    base_today = today_ist(now)

    # Check explicit ISO/DMY date first
    iso_match = _ISO_DATE_RE.search(text)
    if iso_match:
        result.raw_date_found = True
        try:
            parsed = date.fromisoformat(iso_match.group(1))
            result.target_date = parsed
            result.day_offset = (parsed - base_today).days
        except ValueError:
            result.target_date = None
    else:
        dmy_match = _DMY_DATE_RE.search(text)
        if dmy_match:
            result.raw_date_found = True
            day_s, month_s, year_s = dmy_match.groups()
            try:
                parsed = date(int(year_s), int(month_s), int(day_s))
                result.target_date = parsed
                result.day_offset = (parsed - base_today).days
            except ValueError:
                result.target_date = None
        # Check "day after tomorrow" BEFORE "tomorrow" (contains substring "tomorrow" / "நாளை"!).
        elif any(p.search(text) for p in _DAY_OFFSET_2_PATTERNS):
            result.raw_date_found = True
            result.day_offset = 2
            result.target_date = base_today + timedelta(days=2)
        elif any(p.search(text) for p in _DAY_OFFSET_1_PATTERNS):
            result.raw_date_found = True
            result.day_offset = 1
            result.target_date = base_today + timedelta(days=1)
        elif any(p.search(text) for p in _DAY_OFFSET_0_PATTERNS):
            result.raw_date_found = True
            result.day_offset = 0
            result.target_date = base_today

    for slot_name, patterns in _SLOT_PATTERNS:
        if any(p.search(text) for p in patterns):
            result.slot = slot_name
            break

    return result


def extract_pincode(text: str) -> str | None:
    """Extract a pincode candidate (4-7 digits) preferring labeled matches."""
    labeled = _LABELED_PIN_RE.search(text)
    if labeled:
        return labeled.group(1)
    candidates = _STANDALONE_PIN_RE.findall(text)
    if not candidates:
        return None
    # Prefer 5-7 digit numeric tokens (avoids matching 4-digit years when pin exists).
    long_candidates = [c for c in candidates if len(c) >= 5]
    if long_candidates:
        return long_candidates[-1]
    return candidates[-1]


def extract_address(text: str) -> ParsedAddress:
    """Extract ``line1``, ``landmark``, and ``pincode`` while preserving original script."""
    cleaned = text.strip()
    pincode = extract_pincode(cleaned)

    # Pure pincode correction turn (e.g. "Sorry, 411021 hai" / "மன்னிக்கவும், 641012").
    if pincode and not re.search(
        r"(?i)\b(?:flat|house|plot|b-\d+|sector|lane|nagar|colony|apartment|apartments|"
        r"extension|cross|road|marg|street|atm|school|temple|fresh|near|landmark)\b",
        cleaned,
    ):
        return ParsedAddress(pincode=pincode)

    body = _ADDRESS_INTRO_RE.sub("", cleaned).strip()
    body = _PIN_TAIL_RE.sub("", body).strip(" ,.;।")

    landmark: str | None = None
    line1: str | None = None

    for pattern in _LANDMARK_SPLIT_PATTERNS:
        match = pattern.search(body)
        if match:
            if pattern is _LANDMARK_SPLIT_PATTERNS[0]:
                landmark = match.group(1).strip(" ,.;।")
                line1 = body[: match.start()].strip(" ,.;।")
            else:
                landmark = match.group(1).strip(" ,.;।")
                line1 = body[: match.start()].strip(" ,.;।")
            break

    if line1 is None and body and _ADDRESS_HINT_RE.search(cleaned):
        line1 = body

    return ParsedAddress(
        line1=line1 or None,
        landmark=landmark or None,
        pincode=pincode,
    )


def has_prepaid_intent(text: str) -> bool:
    """Return True if customer wants to switch from COD to online/prepaid."""
    return bool(_PREPAID_RE.search(text))


def extract_refusal_intent(text: str) -> str | None:
    """Return ``never_ordered``, ``refused``, or ``None``."""
    if _NEVER_ORDERED_RE.search(text):
        return "never_ordered"
    if _REFUSAL_RE.search(text):
        return "refused"
    return None
