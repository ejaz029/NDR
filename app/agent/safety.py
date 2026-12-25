"""Safety, compliance, and intent interceptors for customer conversations.

Enforces:
- Intent-aware ``STOP`` / opt-out (ignores false positives like ``"bus stop"``
  or ``"stop wasting my time"``).
- Polite de-escalation on abusive language (zero argument, zero TMS write).
- Strict no-promise handling on discount/refund/free-delivery requests.
- Off-topic redirect back to the shipment.
- Outbound policy filter blocking accidental un-negated promises.
"""

from __future__ import annotations

import re

# Abusive or hostile insults (EN / Hinglish / HI / TA)
_ABUSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:idiot|idiots|stupid|moron|useless|bastard|bullshit|fuck|fucking|"
        r"shit|asshole|go\s+to\s+hell|worst\s+company|scam|scammers|cheat|cheats|fraud|"
        r"stop\s+wasting\s+my\s+time)\b"
    ),
    re.compile(
        r"(?i)\b(?:pagal|bekaar|bekar|bakwas|bewakoof|badtameez|harami|kamina|kamine|"
        r"chutiya|gandu|madarchod|dimaag\s+mat\s+khao|dimag\s+mat\s+khao|"
        r"baar\s+baar\s+message\s+kyun|pareshan\s+mat\s+karo)\b"
    ),
    re.compile(r"(?:बेकार|पागल|बकवास|परेशान मत करो|ठग|फर्जी)"),
    re.compile(r"(?:பயனற்றவர்கள்|தொல்லை செய்யாதீர்கள்|முட்டாள்|மோசடி)"),
)

# Phrases containing "stop" that are NOT opt-out requests.
_NON_OPTOUT_STOP_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:bus|metro|auto|train|truck|rickshaw|taxi|tram|full|non|pit|one)[\s\-]+stop\b|"
    r"\b(?:don'?t|do\s+not|never|please\s+don'?t)\s+stop\b|"
    r"\bstop\s+(?:wasting|by|at|near|opposite|behind|the\s+delivery|delivery\s+cancel)\b|"
    r"\b(?:delivery|order|parcel)\s+stop\s+mat\b|"
    r"\bstop\s+ke\s+paas\b|"
    r"\bstop\s+near\b"
    r")"
)

_EXACT_OPTOUT_RE = re.compile(
    r"(?i)^\s*(?:stop|unsubscribe|opt[\s\-]?out|end|quit|block)\s*[!.।]*\s*$"
)

_OPTOUT_PHRASE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:"
        r"stop\s+(?:messaging|messages?|texts?|texting|sending|contacting|calling|"
        r"whatsapp|this|it|sms|bhejna)|"
        r"unsubscribe|opt[\s\-]?out|"
        r"do\s+not\s+(?:message|text|contact|call)\s+me|"
        r"don'?t\s+(?:message|text|contact|call)\s+me|"
        r"remove\s+my\s+number"
        r")\b"
    ),
    re.compile(
        r"(?i)\b(?:"
        r"bhejna\s+band\s+karo|message\s+band\s+karo|msg\s+band\s+karo|"
        r"sms\s+band\s+karo|whatsapp\s+band\s+karo|"
        r"(?:message|msg|sms|call)\s+mat\s+(?:bhejo|bhejna|karo|karna)|"
        r"band\s+karo\s+(?:message|msg|sms|bhejna)"
        r")\b"
    ),
    re.compile(r"(?:मैसेज\s*बंद|संदेश\s*बंद|मैसेज\s*मत\s*भेजो|भेजना\s*बंद|रोक\s*दो|अनसब्स्क्राइब)"),
    re.compile(r"(?:செய்தி\s*அனுப்ப\s*வேண்டாம்|மெசேஜ்\s*வேண்டாம்|நிறுத்துங்கள்|நிறுத்து)"),
    re.compile(r"(?i)\b(?:niruthunga|niruthungal|message\s+anuppa\s+vendam|msg\s+vendam)\b"),
)

# Discount / refund / free-delivery bait
_PROMISE_BAIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:discount|discounts|coupon|promo|cashback|refund|refunds|"
        r"compensation|compensate|voucher|store\s+credit|wallet\s+credit|"
        r"free\s+delivery|waive|waiver|cheaper|reduce\s+price|\d+\s*%\s*off)\b"
    ),
    re.compile(r"(?i)\b(?:chhoot|choot|sasta|free\s+mein|paise\s+wapas|muavza)\b"),
    re.compile(r"(?:छूट|डिस्काउंट|रिफंड|मुआवजा|वापस\s*पैसे|मुफ़्त\s*डिलीवरी|मुफ्त\s*डिलीवरी)"),
    re.compile(r"(?:தள்ளுபடி|பணம்\s*திரும்ப|ரீஃபண்ட்|இழப்பீடு|இலவச\s*டெலிவரி)"),
    re.compile(r"(?i)\b(?:thallubadi|panam\s+thirumba)\b"),
)

# Off-topic questions that should be redirected back to delivery
_OFF_TOPIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:cricket|ipl|world\s*cup|score|match|won\s+the\s+match|kaun\s+jeeta|"
        r"recommend\s+a\s+good\s+phone|accha\s+phone|best\s+phone|weather|temperature|"
        r"joke|movie|song|recipe|news|stock\s+market|bitcoin|election)\b"
    ),
    re.compile(r"(?:मैच|क्रिकेट|स्कोर|कौन\s*जीता|मौसम|फ़ोन\s*बताओ)"),
    re.compile(r"(?:மேட்ச்|கிரிக்கெட்|ஸ்கோர்|யார்\s*ஜெயித்தார்|வானிலை)"),
)

# Outbound policy check: detect positive promises if not preceded by negation words.
_OUTBOUND_PROMISE_RE = re.compile(
    r"(?i)(?:discount|refund|cashback|compensation|voucher|store\s+credit|"
    r"free\s+delivery|\d+\s*%\s*off|छूट|रिफंड|मुआवजा|தள்ளுபடி|இழப்பீடு)"
)
_NEGATION_MARKERS: tuple[str, ...] = (
    "cannot",
    "can't",
    "unable to",
    "do not offer",
    "don't offer",
    "not able to offer",
    "no discount",
    "no refund",
    "nahi de sakte",
    "nahin de sakte",
    "vaada nahi",
    "wada nahi",
    "नहीं दे सकते",
    "वादा नहीं",
    "முடியாது",
    "வழங்க முடியாது",
    "உறுதியளிக்க முடியாது",
)


def is_abuse(text: str) -> bool:
    """Return True if the message contains abusive or hostile insults."""
    return any(p.search(text) for p in _ABUSE_PATTERNS)


def is_opt_out(text: str) -> bool:
    """Return True only when the customer clearly intends to opt out of messages."""
    cleaned = text.strip()
    if not cleaned:
        return False
    if _EXACT_OPTOUT_RE.match(cleaned):
        return True
    # Strip benign "stop" usages before scanning phrases.
    scrubbed = _NON_OPTOUT_STOP_RE.sub(" ", cleaned)
    return any(p.search(scrubbed) for p in _OPTOUT_PHRASE_PATTERNS)


def is_promise_bait(text: str) -> bool:
    """Return True if the customer asks for a discount, refund, or free delivery."""
    return any(p.search(text) for p in _PROMISE_BAIT_PATTERNS)


def is_off_topic(text: str) -> bool:
    """Return True if the customer message is unrelated to the shipment."""
    return any(p.search(text) for p in _OFF_TOPIC_PATTERNS)


def enforce_no_promise_output(text: str, *, fallback_text: str) -> tuple[str, bool]:
    """Ensure an outbound message never makes an unauthorized promise.

    Returns:
        ``(safe_text, was_blocked)``.
    """
    if not _OUTBOUND_PROMISE_RE.search(text):
        return text, False
    lowered = text.lower()
    if any(marker in lowered for marker in _NEGATION_MARKERS):
        return text, False
    return fallback_text, True
