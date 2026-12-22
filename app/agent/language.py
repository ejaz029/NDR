"""Language and script detection for English, Hinglish, Hindi, and Tamil.

Supports both native scripts (Devanagari, Tamil) and Romanized Hinglish /
Tanglish. Never assumes the NDR record's ``preferred_language`` is accurate
once the customer replies.
"""

from __future__ import annotations

import re

SUPPORTED_LANGUAGES: frozenset[str] = frozenset({"en", "hinglish", "hi", "ta"})

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_WORD_RE = re.compile(r"[a-zA-Z]+")

_CITY_DEFAULT_LANGUAGE: dict[str, str] = {
    "chennai": "ta",
    "coimbatore": "ta",
    "madurai": "ta",
    "delhi": "hi",
    "new delhi": "hi",
    "lucknow": "hi",
    "patna": "hi",
    "jaipur": "hi",
    "mumbai": "hi",
    "bengaluru": "en",
    "bangalore": "en",
    "hyderabad": "en",
    "pune": "en",
}

_HINGLISH_KEYWORDS = frozenset(
    {
        "haan",
        "ha",
        "nahi",
        "nahin",
        "kal",
        "parso",
        "parson",
        "aaj",
        "subah",
        "dopahar",
        "shaam",
        "sham",
        "ghar",
        "galat",
        "paas",
        "chahiye",
        "bhej",
        "bhejo",
        "bhejna",
        "band",
        "karo",
        "kya",
        "kyun",
        "kyon",
        "hoon",
        "hai",
        "tha",
        "thi",
        "maine",
        "mera",
        "meri",
        "wapas",
        "radd",
        "bekaar",
        "bekar",
        "pagal",
        "chhoot",
        "pehle",
        "phir",
        "lunga",
        "lungi",
        "bhaiya",
        "sahi",
        "theek",
        "thik",
        "nakad",
        "dimaag",
        "accha",
        "batao",
        "jeeta",
        "mat",
        "abhi",
        "de",
        "do",
        "jao",
        "karta",
        "sakta",
        "toh",
        "yaar",
        "khao",
        "le",
        "aana",
    }
)

_TANGLISH_KEYWORDS = frozenset(
    {
        "naalai",
        "nalai",
        "marunaal",
        "kaalai",
        "kalai",
        "mathiyam",
        "madhiyam",
        "maalai",
        "malai",
        "venum",
        "vendum",
        "vendam",
        "illai",
        "aam",
        "sari",
        "mugavari",
        "thavaru",
        "arugil",
        "panam",
        "anuppunga",
        "anuppungal",
        "niruthunga",
        "niruthu",
        "thallubadi",
        "mannikkavum",
        "rattu",
        "thiruppi",
        "kudunga",
        "seluthalama",
        "varungal",
        "vaanga",
    }
)

_ENGLISH_KEYWORDS = frozenset(
    {
        "yes",
        "no",
        "correct",
        "wrong",
        "tomorrow",
        "today",
        "morning",
        "afternoon",
        "evening",
        "address",
        "landmark",
        "near",
        "house",
        "missing",
        "pincode",
        "please",
        "sorry",
        "cancel",
        "return",
        "ordered",
        "never",
        "want",
        "anymore",
        "online",
        "prepaid",
        "cash",
        "link",
        "deliver",
        "delivery",
        "travelling",
        "missed",
        "call",
        "discount",
        "refund",
        "cricket",
        "score",
        "recommend",
        "good",
        "worst",
        "company",
        "idiots",
        "useless",
        "wasting",
        "time",
        "change",
        "instead",
        "send",
    }
)


def detect_initial_language(preferred_language: str | None, city: str = "") -> str:
    """Choose the initial outbound language from ``preferred_language`` or city fallback."""
    if preferred_language:
        norm = preferred_language.strip().lower()
        if norm in SUPPORTED_LANGUAGES:
            return norm
        if norm.startswith("hi"):
            return "hi"
        if norm.startswith("ta"):
            return "ta"
        if norm.startswith("en"):
            return "en"
    city_key = city.strip().lower()
    return _CITY_DEFAULT_LANGUAGE.get(city_key, "en")


def detect_turn_language(text: str, current_language: str = "en") -> str:
    """Detect customer language on a turn, allowing mid-conversation switching.

    Neutral bare tokens (such as ``"STOP"``, ``"OK"``, or a bare pincode) keep
    ``current_language`` so the customer receives replies in their active language.
    """
    cleaned = text.strip()
    if not cleaned:
        return current_language if current_language in SUPPORTED_LANGUAGES else "en"

    # Native scripts have highest confidence even when mixed with English street names.
    if _DEVANAGARI_RE.search(cleaned):
        return "hi"
    if _TAMIL_RE.search(cleaned):
        return "ta"

    words = {w.lower() for w in _WORD_RE.findall(cleaned)}
    if not words:
        return current_language if current_language in SUPPORTED_LANGUAGES else "en"

    # Neutral single-word commands keep existing language.
    if words <= {"stop", "ok", "okay", "upi", "pin", "pincode"}:
        return current_language if current_language in SUPPORTED_LANGUAGES else "en"

    hi_score = len(words & _HINGLISH_KEYWORDS)
    ta_score = len(words & _TANGLISH_KEYWORDS)
    en_score = len(words & _ENGLISH_KEYWORDS)

    if ta_score >= 1 and ta_score >= hi_score:
        return "ta"
    if hi_score >= 1:
        # Even one strong Hinglish marker with English nouns ("Address galat hai") is Hinglish.
        return "hinglish"
    if en_score >= 1:
        return "en"

    return current_language if current_language in SUPPORTED_LANGUAGES else "en"
