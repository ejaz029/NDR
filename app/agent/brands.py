"""Per-brand configuration for tone, languages, and allowed actions (G2).

Global safety invariants CANNOT be overridden by any brand config:
- ``opt_out`` (STOP) is always permitted and enforced immediately.
- Unauthorized promises (refunds, discounts, compensation, free delivery) are
  always blocked regardless of brand tone or response style.
- Confirmation-before-write and deterministic validation are always mandatory.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.agent.language import SUPPORTED_LANGUAGES

ALLOWED_TMS_ACTIONS: frozenset[str] = frozenset(
    {"reattempt", "address", "payment_mode", "rto", "opt_out"}
)
CONFIGURABLE_ACTIONS: frozenset[str] = frozenset({"reattempt", "address", "payment_mode", "rto"})

_STYLE_PREFIXES: dict[str, dict[str, str]] = {
    "friendly": {
        "en": "Happy to help with your order! ",
        "hinglish": "Aapki madad karke khushi hogi! ",
        "hi": "आपकी मदद करके खुशी होगी! ",
        "ta": "உங்களுக்கு உதவ மகிழ்ச்சி! ",
    },
    "warm": {
        "en": "We care about your delivery. ",
        "hinglish": "Aapki delivery hamare liye zaroori hai. ",
        "hi": "आपकी डिलीवरी हमारे लिए महत्वपूर्ण है। ",
        "ta": "உங்கள் டெலிவரி எங்களுக்கு முக்கியம். ",
    },
    "crisp": {
        "en": "",
        "hinglish": "",
        "hi": "",
        "ta": "",
    },
    "formal": {
        "en": "Thank you for your time. ",
        "hinglish": "Aapke samay ke liye dhanyavaad. ",
        "hi": "आपके समय के लिए धन्यवाद। ",
        "ta": "உங்கள் நேரத்திற்கு நன்றி. ",
    },
}


@dataclass(frozen=True, slots=True)
class BrandConfig:
    """Immutable brand policy with built-in global safety enforcement."""

    brand_name: str
    tone: str = "crisp"  # friendly | warm | crisp | formal
    supported_languages: frozenset[str] = SUPPORTED_LANGUAGES
    default_language: str = "en"
    allowed_actions: frozenset[str] = CONFIGURABLE_ACTIONS
    allow_promises: bool = False
    require_confirmation: bool = True
    allow_opt_out_override: bool = False

    def __post_init__(self) -> None:
        # Global safety rules cannot be overridden by brand configuration.
        if self.allow_promises:
            raise ValueError("Brand configuration cannot enable refund/discount promises.")
        if not self.require_confirmation:
            raise ValueError("Brand configuration cannot disable confirmation before writes.")
        if self.allow_opt_out_override:
            raise ValueError("Brand configuration cannot disable STOP opt-out.")

        unknown_actions = self.allowed_actions - CONFIGURABLE_ACTIONS
        if unknown_actions:
            raise ValueError(f"Unsupported brand actions: {sorted(unknown_actions)}")

        valid_langs = self.supported_languages & SUPPORTED_LANGUAGES
        if not valid_langs:
            raise ValueError("Brand must support at least one valid language.")
        object.__setattr__(self, "supported_languages", valid_langs)

        if self.default_language not in valid_langs:
            fallback = "en" if "en" in valid_langs else sorted(valid_langs)[0]
            object.__setattr__(self, "default_language", fallback)

        if self.tone not in _STYLE_PREFIXES:
            object.__setattr__(self, "tone", "crisp")

    def resolve_language(self, requested: str) -> str:
        """Return ``requested`` if supported by this brand, else ``default_language``."""
        norm = requested.strip().lower()
        if norm in self.supported_languages:
            return norm
        return self.default_language

    def allows_action(self, action_type: str) -> bool:
        """Return whether ``action_type`` is allowed. ``opt_out`` is ALWAYS allowed."""
        norm = action_type.strip().lower()
        if norm == "opt_out":
            return True
        if norm not in ALLOWED_TMS_ACTIONS:
            return False
        return norm in self.allowed_actions

    def style_prefix(self, language: str) -> str:
        """Return safe, short tone prefix for ``language``."""
        resolved = self.resolve_language(language)
        return _STYLE_PREFIXES.get(self.tone, _STYLE_PREFIXES["crisp"]).get(resolved, "")


DEFAULT_BRAND_CONFIG = BrandConfig(
    brand_name="Default",
    tone="crisp",
    supported_languages=SUPPORTED_LANGUAGES,
    default_language="en",
    allowed_actions=CONFIGURABLE_ACTIONS,
)

# All 10 pilot brands identified in ndr_events.jsonl
PILOT_BRAND_CONFIGS: dict[str, BrandConfig] = {
    "bewakoof": BrandConfig(brand_name="Bewakoof", tone="friendly"),
    "boat": BrandConfig(brand_name="boAt", tone="crisp"),
    "mamaearth": BrandConfig(brand_name="Mamaearth", tone="warm"),
    "plum": BrandConfig(brand_name="Plum", tone="warm"),
    "snitch": BrandConfig(brand_name="Snitch", tone="crisp"),
    "the souled store": BrandConfig(brand_name="The Souled Store", tone="friendly"),
    "bombay shaving co": BrandConfig(brand_name="Bombay Shaving Co", tone="formal"),
    "lenskart lite": BrandConfig(brand_name="Lenskart Lite", tone="formal"),
    "sugar cosmetics": BrandConfig(brand_name="Sugar Cosmetics", tone="warm"),
    "wakefit": BrandConfig(brand_name="Wakefit", tone="warm"),
}


class BrandRegistry:
    """Lookup registry for per-brand configurations with safe unknown-brand fallback."""

    def __init__(
        self,
        configs: dict[str, BrandConfig] | None = None,
        *,
        default: BrandConfig = DEFAULT_BRAND_CONFIG,
    ) -> None:
        source = PILOT_BRAND_CONFIGS if configs is None else configs
        self._configs = {k.strip().lower(): v for k, v in source.items()}
        self._default = default

    def get(self, brand_name: str | None) -> BrandConfig:
        """Return configured ``BrandConfig`` or safe default fallback."""
        if not brand_name:
            return self._default
        return self._configs.get(brand_name.strip().lower(), self._default)


def get_default_brand_registry() -> BrandRegistry:
    """Return the default registry containing all 10 pilot brands + safe fallback."""
    return BrandRegistry()


def disallowed_action_message(language: str, action_type: str, brand_name: str) -> str:
    """Polite reply when a brand policy or global allowlist blocks an action."""
    label = action_type.replace("_", " ") if action_type in CONFIGURABLE_ACTIONS else "that action"
    return {
        "en": (
            f"Sorry, {label} is not available for {brand_name} orders via chat. "
            "I have flagged this for our operations team to assist you."
        ),
        "hinglish": (
            f"Maaf kijiye, {brand_name} orders ke liye {label} chat par available nahi hai. "
            "Maine ise operations team ko help ke liye bhej diya hai."
        ),
        "hi": (
            f"क्षमा करें, {brand_name} ऑर्डर के लिए {label} चैट पर उपलब्ध नहीं है। "
            "मैंने सहायता के लिए इसे हमारी ऑपरेशंस टीम को भेज दिया है।"
        ),
        "ta": (
            f"மன்னிக்கவும், {brand_name} ஆர்டர்களுக்கு {label} சாட் மூலம் கிடைக்காது. "
            "உதவிக்காக செயல்பாட்டுக் குழுவிற்கு அனுப்பியுள்ளேன்."
        ),
    }.get(language, f"Sorry, {label} is not available for {brand_name} orders via chat.")
