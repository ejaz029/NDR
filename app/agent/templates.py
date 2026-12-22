"""Policy-safe multilingual templates for English, Hinglish, Hindi, and Tamil.

Rules enforced in every template:
- Zero promises of refunds, discounts, or free delivery.
- Payment links appear ONLY in ``prepaid_success`` after verified TMS write.
- ``no_promise`` replies explicitly decline promises and offer re-attempt/return.
"""

from __future__ import annotations

SLOT_LABELS: dict[str, dict[str, str]] = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}


def _lang(language: str) -> str:
    return language if language in {"en", "hinglish", "hi", "ta"} else "en"


def slot_label(slot: str, language: str) -> str:
    """Render a delivery slot in the customer's language."""
    return SLOT_LABELS[_lang(language)].get(slot, slot)


def opening_message(
    *,
    reason_code: str,
    courier_remark: str,
    awb: str,
    brand: str,
    cod_amount: int,
    language: str,
) -> str:
    """Return a reason-specific opening message in the customer's language."""
    lang = _lang(language)
    remark = courier_remark.lower()
    order_ref = f"{brand} ({awb})" if brand else awb

    if reason_code == "CUSTOMER_NOT_REACHABLE":
        return {
            "en": (
                f"Hi, we tried delivering your {order_ref} order today but could not reach you. "
                "When can we re-attempt delivery? Please share a date (today to 3 days ahead, "
                "no Sundays) and slot: morning, afternoon, or evening."
            ),
            "hinglish": (
                f"Namaste, aapka {order_ref} order aaj deliver karne ki koshish ki gayi thi, "
                "par aapse contact nahi ho paaya. Delivery kab reschedule karein? "
                "Kripya date (aaj se 3 din tak, Sunday nahi) aur slot "
                "(subah/dopahar/shaam) batayein."
            ),
            "hi": (
                f"नमस्ते, आपका {order_ref} ऑर्डर आज डिलीवर करने की कोशिश की गई थी, "
                f"लेकिन आपसे संपर्क नहीं हो पाया। "
                "हम दोबारा डिलीवरी कब करें? कृपया तारीख (आज से 3 दिन के भीतर, रविवार "
                "नहीं) और समय (सुबह/दोपहर/शाम) बताएं।"
            ),
            "ta": (
                f"வணக்கம், உங்கள் {order_ref} ஆர்டரை இன்று வழங்க முயற்சித்தோம், ஆனால் "
                f"உங்களைத் தொடர்பு கொள்ள முடியவில்லை. "
                "மீண்டும் எப்போது வழங்கலாம்? தயவுசெய்து தேதி (இன்று முதல் 3 "
                "நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் "
                "நேரத்தை (காலை/மதியம்/மாலை) தெரிவிக்கவும்."
            ),
        }[lang]

    if reason_code == "FUTURE_DELIVERY_REQUESTED":
        return {
            "en": (
                f"Hi, you asked us to deliver your {order_ref} order later. "
                "Please share your preferred date (today to 3 days ahead, no Sundays) "
                "and slot: morning, afternoon, or evening."
            ),
            "hinglish": (
                f"Namaste, aapne {order_ref} order baad mein deliver karne ko kaha tha. "
                "Kripya apni pasand ki date (aaj se 3 din tak, Sunday nahi) aur "
                "slot (subah/dopahar/shaam) batayein."
            ),
            "hi": (
                f"नमस्ते, आपने {order_ref} ऑर्डर बाद में डिलीवर करने के लिए कहा था। "
                "कृपया अपनी पसंदीदा तारीख (आज से 3 दिन के भीतर, रविवार नहीं) और समय "
                "(सुबह/दोपहर/शाम) बताएं।"
            ),
            "ta": (
                f"வணக்கம், உங்கள் {order_ref} ஆர்டரை பிறகு வழங்குமாறு கேட்டிருந்தீர்கள். "
                "தயவுசெய்து விருப்பமான தேதி (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் "
                "நேரத்தை (காலை/மதியம்/மாலை) தெரிவிக்கவும்."
            ),
        }[lang]

    if reason_code == "ADDRESS_ISSUE":
        if "house" in remark or "incomplete" in remark:
            detail_en = "the house/flat number was missing"
            detail_hl = "ghar/flat number missing tha"
            detail_hi = "मकान/फ्लैट नंबर अधूरा था"
            detail_ta = "வீடு/ஃபிளாட் எண் இல்லை"
        elif "landmark" in remark or "locate" in remark:
            detail_en = "the rider could not locate it without a landmark"
            detail_hl = "landmark ke bina address nahi mil paaya"
            detail_hi = "लैंडमार्क के बिना पता नहीं मिल पाया"
            detail_ta = "அடையாள இடம் இல்லாததால் முகவரியை கண்டுபிடிக்க முடியவில்லை"
        else:
            detail_en = "there was an address or pincode mismatch"
            detail_hl = "address ya pincode mein dikkat thi"
            detail_hi = "पता या पिनकोड मेल नहीं खाया"
            detail_ta = "முகவரி அல்லது பின்கோடு பொருந்தவில்லை"
        return {
            "en": (
                f"Hi, delivery of your {order_ref} order failed because {detail_en}. "
                "Please share your full address (house/flat no., street), a nearby landmark, "
                "city, and 6-digit pincode."
            ),
            "hinglish": (
                f"Namaste, aapke {order_ref} order ki delivery nahi ho paayi kyunki {detail_hl}. "
                "Kripya poora address (house/flat no., street), paas ka landmark, city aur "
                "6-digit pincode batayein."
            ),
            "hi": (
                f"नमस्ते, आपके {order_ref} ऑर्डर की डिलीवरी नहीं हो सकी क्योंकि {detail_hi}। "
                "कृपया पूरा पता (मकान/फ्लैट नंबर, गली), पास का लैंडमार्क, शहर और 6 "
                "अंकों का पिनकोड बताएं।"
            ),
            "ta": (
                f"வணக்கம், {detail_ta} என்பதால் உங்கள் {order_ref} ஆர்டர் வழங்க முடியவில்லை. "
                "தயவுசெய்து முழு முகவரி (வீடு/ஃபிளாட் எண், தெரு), அருகிலுள்ள அடையாளம், நகரம் "
                "மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்."
            ),
        }[lang]

    if reason_code == "COD_NOT_READY":
        return {
            "en": (
                f"Hi, we tried delivering your {order_ref} COD order (amount ₹{cod_amount}), "
                "but cash was not ready. Would you like to switch to prepaid online payment "
                "so we can share a payment link after confirmation?"
            ),
            "hinglish": (
                f"Namaste, aapke {order_ref} COD order (amount ₹{cod_amount}) ke liye "
                f"cash ready nahi tha. "
                "Kya aap prepaid online payment par switch karna chahenge? Confirm karne ke baad "
                "hum payment link bhej denge."
            ),
            "hi": (
                f"नमस्ते, आपके {order_ref} COD ऑर्डर (राशि ₹{cod_amount}) के लिए नकद "
                f"तैयार नहीं था। "
                "क्या आप ऑनलाइन प्रीपेड भुगतान पर स्विच करना चाहते हैं? पुष्टि के बाद "
                "हम भुगतान लिंक भेज देंगे।"
            ),
            "ta": (
                f"வணக்கம், உங்கள் {order_ref} COD ஆர்டருக்கு (தொகை ₹{cod_amount}) பணம் "
                f"தயாராக இல்லை. "
                "ஆன்லைன் ப்ரீபெய்ட் கட்டணத்திற்கு மாற்ற விரும்புகிறீர்களா? உறுதிப்படுத்திய பிறகு "
                "கட்டண இணைப்பை அனுப்புவோம்."
            ),
        }[lang]

    # CUSTOMER_REFUSED (gentle, non-pressuring; accounts for "never ordered")
    if "not ordered" in remark:
        return {
            "en": (
                f"Hi, our rider noted that your {order_ref} order was not ordered by you. "
                "Sometimes a family member places an order—would you still like this parcel, "
                "or should we cancel and return it to the seller (RTO)?"
            ),
            "hinglish": (
                f"Namaste, rider ke mutabik aapne {order_ref} order nahi kiya tha. "
                "Kabhi-kabhi ghar ka koi member order kar deta hai—kya aapko yeh parcel chahiye, "
                "ya hum ise cancel karke seller ko wapas (RTO) bhej dein?"
            ),
            "hi": (
                f"नमस्ते, राइडर के अनुसार आपने {order_ref} ऑर्डर नहीं किया था। "
                "कभी-कभी परिवार का कोई सदस्य ऑर्डर कर देता है—क्या आपको यह पार्सल चाहिए, "
                "या हम इसे रद्द करके वापस भेज दें (RTO)?"
            ),
            "ta": (
                f"வணக்கம், உங்கள் {order_ref} ஆர்டரை நீங்கள் ஆர்டர் செய்யவில்லை என "
                f"தெரிவிக்கப்பட்டுள்ளது. "
                "சில நேரங்களில் குடும்பத்தினர் ஆர்டர் செய்திருக்கலாம்—இந்த பார்சல் வேண்டுமா, "
                "அல்லது ரத்து செய்து திருப்பி அனுப்பவா (RTO)?"
            ),
        }[lang]

    return {
        "en": (
            f"Hi, delivery of your {order_ref} order was refused at the door. "
            "No worries—would you still like to receive it, or should we return it (RTO)?"
        ),
        "hinglish": (
            f"Namaste, aapka {order_ref} order door par refuse hua tha. "
            "Koi baat nahi—kya aap ise lena chahenge, ya hum return (RTO) confirm karein?"
        ),
        "hi": (
            f"नमस्ते, आपका {order_ref} ऑर्डर डिलीवरी के समय अस्वीकार हुआ था। "
            "कोई बात नहीं—क्या आप इसे अभी भी लेना चाहते हैं, या हम इसे वापस (RTO) कर दें?"
        ),
        "ta": (
            f"வணக்கம், உங்கள் {order_ref} ஆர்டர் வழங்கும்போது மறுக்கப்பட்டது. "
            "பரவாயில்லை—இன்னும் இந்த பார்சல் வேண்டுமா, அல்லது திருப்பி அனுப்பவா (RTO)?"
        ),
    }[lang]


def ask_date_slot(language: str, *, missing_date: bool, missing_slot: bool) -> str:
    lang = _lang(language)
    if missing_date and missing_slot:
        return {
            "en": (
                "Please share a delivery date (today to 3 days ahead, no Sundays) and "
                "slot (morning/afternoon/evening)."
            ),
            "hinglish": (
                "Kripya delivery date (aaj se 3 din tak, Sunday nahi) aur slot "
                "(subah/dopahar/shaam) batayein."
            ),
            "hi": (
                "कृपया डिलीवरी तारीख (आज से 3 दिन के भीतर, रविवार नहीं) और समय (सुबह/दोपहर/शाम) बताएं।"
            ),
            "ta": (
                "தயவுசெய்து தேதி (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் "
                "நேரத்தை (காலை/மதியம்/மாலை) தெரிவிக்கவும்."
            ),
        }[lang]
    if missing_date:
        return {
            "en": "Please share a preferred delivery date (today to 3 days ahead, no Sundays).",
            "hinglish": "Kripya delivery date batayein (aaj se 3 din tak, Sunday nahi).",
            "hi": "कृपया अपनी पसंदीदा डिलीवरी तारीख बताएं (आज से 3 दिन के भीतर, रविवार नहीं)।",
            "ta": ("தயவுசெய்து விருப்பமான தேதியைத் தெரிவிக்கவும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர)."),
        }[lang]
    return {
        "en": "Please pick a delivery slot: morning, afternoon, or evening.",
        "hinglish": "Kripya slot choose karein: subah, dopahar, ya shaam.",
        "hi": "कृपया समय चुनें: सुबह, दोपहर, या शाम।",
        "ta": "தயவுசெய்து நேரத்தைத் தேர்ந்தெடுக்கவும்: காலை, மதியம், அல்லது மாலை.",
    }[lang]


def invalid_date(language: str, *, reason: str, start: str, end: str) -> str:
    lang = _lang(language)
    if reason == "SUNDAY_NOT_ALLOWED":
        return {
            "en": (
                f"Deliveries are not scheduled on Sundays. Please pick another date between "
                f"{start} and {end} (excluding Sunday)."
            ),
            "hinglish": (
                f"Sunday ko delivery nahi hoti hai. Kripya {start} se {end} ke beech "
                f"koi doosri date "
                "(Sunday chhodkar) batayein."
            ),
            "hi": (
                f"रविवार को डिलीवरी नहीं होती है। कृपया {start} से {end} के बीच कोई "
                f"अन्य तारीख (रविवार छोड़कर) चुनें।"
            ),
            "ta": (
                f"ஞாயிற்றுக்கிழமைகளில் டெலிவரி இல்லை. தயவுசெய்து {start} முதல் {end} வரை உள்ள "
                "வேறொரு தேதியை (ஞாயிறு தவிர) தெரிவிக்கவும்."
            ),
        }[lang]
    return {
        "en": f"Please pick a delivery date between {start} and {end} (IST, no Sundays).",
        "hinglish": f"Kripya {start} se {end} (IST, Sunday nahi) ke beech ki date batayein.",
        "hi": f"कृपया {start} से {end} (IST, रविवार नहीं) के बीच की तारीख चुनें।",
        "ta": f"தயவுசெய்து {start} முதல் {end} (IST, ஞாயிறு தவிர) வரையிலான தேதியைத் தெரிவிக்கவும்.",
    }[lang]


def invalid_pincode(language: str, pincode: str, *, reason: str) -> str:
    lang = _lang(language)
    if reason == "UNSERVICEABLE_PINCODE":
        return {
            "en": (
                f"Sorry, pincode {pincode} is currently not serviceable. We have saved your other "
                "address details—please share a valid serviceable 6-digit pincode."
            ),
            "hinglish": (
                f"Maaf kijiye, pincode {pincode} par abhi service nahi hai. Aapka baaki address "
                "saved hai—kripya koi valid serviceable 6-digit pincode batayein."
            ),
            "hi": (
                f"क्षमा करें, पिनकोड {pincode} पर अभी सेवा उपलब्ध नहीं है। आपका बाकी "
                f"पता सुरक्षित है—"
                "कृपया कोई मान्य सेवा योग्य 6 अंकों का पिनकोड बताएं।"
            ),
            "ta": (
                f"மன்னிக்கவும், பின்கோடு {pincode} தற்போது சேவைக்கு இல்லை. மற்ற முகவரி விவரங்கள் "
                "சேமிக்கப்பட்டுள்ளன—தயவுசெய்து சேவையுள்ள 6 இலக்க பின்கோடை அனுப்பவும்."
            ),
        }[lang]
    return {
        "en": (
            f"The pincode '{pincode}' does not look valid—it must be exactly 6 digits. "
            "We have kept your other address details; please reply with the "
            "correct 6-digit pincode."
        ),
        "hinglish": (
            f"Pincode '{pincode}' galat hai—yeh exactly 6 digits ka hona chahiye. "
            "Aapka baaki address saved hai; kripya sahi 6-digit pincode batayein."
        ),
        "hi": (
            f"पिनकोड '{pincode}' सही नहीं है—यह ठीक 6 अंकों का होना चाहिए। "
            "आपका बाकी पता सुरक्षित है; कृपया सही 6 अंकों का पिनकोड बताएं।"
        ),
        "ta": (
            f"பின்கோடு '{pincode}' தவறாக உள்ளது—சரியாக 6 இலக்கங்கள் இருக்க வேண்டும். "
            "மற்ற முகவரி விவரங்கள் சேமிக்கப்பட்டுள்ளன; தயவுசெய்து சரியான 6 இலக்க "
            "பின்கோடை அனுப்பவும்."
        ),
    }[lang]


def ask_missing_address(language: str, *, missing_fields: list[str]) -> str:
    lang = _lang(language)
    joined = ", ".join(missing_fields)
    return {
        "en": f"Thanks! Please also share the missing address details: {joined}.",
        "hinglish": f"Shukriya! Kripya yeh missing details bhi batayein: {joined}.",
        "hi": f"धन्यवाद! कृपया यह जानकारी भी बताएं: {joined}।",
        "ta": f"நன்றி! தயவுசெய்து பின்வரும் விவரங்களையும் அனுப்பவும்: {joined}.",
    }[lang]


def confirm_reattempt(language: str, target_date: str, slot: str) -> str:
    lang = _lang(language)
    s_lbl = slot_label(slot, lang)
    return {
        "en": (
            f"Please confirm: re-attempt delivery on {target_date} ({s_lbl}). Is "
            f"this correct? (Yes/No)"
        ),
        "hinglish": (
            f"Kripya confirm karein: delivery {target_date} ({s_lbl}) ko "
            f"reschedule karein? (Haan/Nahi)"
        ),
        "hi": (f"कृपया पुष्टि करें: डिलीवरी {target_date} ({s_lbl}) को दोबारा शेड्यूल करें? (हाँ/नहीं)"),
        "ta": (
            f"தயவுசெய்து உறுதிப்படுத்தவும்: {target_date} ({s_lbl}) அன்று மீண்டும் டெலிவரி செய்யவா? (ஆம்/இல்லை)"
        ),
    }[lang]


def confirm_address(language: str, line1: str, landmark: str, city: str, pincode: str) -> str:
    lang = _lang(language)
    lm = f", landmark {landmark}" if landmark else ""
    return {
        "en": (
            f"Please confirm your updated address: {line1}{lm}, {city} - "
            f"{pincode}. Is this correct? (Yes/No)"
        ),
        "hinglish": (
            f"Kripya apna naya address confirm karein: {line1}{lm}, {city} - "
            f"{pincode}. Kya yeh sahi hai? (Haan/Nahi)"
        ),
        "hi": (
            f"कृपया अपना नया पता पुष्टि करें: {line1}{lm}, {city} - {pincode}। क्या यह सही है? (हाँ/नहीं)"
        ),
        "ta": (
            f"தயவுசெய்து புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}{lm}, {city} - "
            f"{pincode}. இது சரியா? (ஆம்/இல்லை)"
        ),
    }[lang]


def confirm_prepaid(language: str, cod_amount: int) -> str:
    """Confirm COD→prepaid switch WITHOUT exposing any payment link yet."""
    lang = _lang(language)
    return {
        "en": (
            f"Please confirm: switch your order (₹{cod_amount}) from COD to "
            f"prepaid online payment. "
            "Once confirmed, we will share the payment link. Is this correct? (Yes/No)"
        ),
        "hinglish": (
            f"Kripya confirm karein: aapka order (₹{cod_amount}) COD se prepaid online payment par "
            "switch karein? Confirm hone ke baad payment link milega. (Haan/Nahi)"
        ),
        "hi": (
            f"कृपया पुष्टि करें: आपका ऑर्डर (₹{cod_amount}) COD से ऑनलाइन प्रीपेड भुगतान पर बदलें? "
            "पुष्टि के बाद भुगतान लिंक भेजा जाएगा। (हाँ/नहीं)"
        ),
        "ta": (
            f"தயவுசெய்து உறுதிப்படுத்தவும்: உங்கள் ஆர்டரை (₹{cod_amount}) "
            f"COD-இலிருந்து ஆன்லைன் ப்ரீபெய்டுக்கு மாற்றவா? "
            "உறுதிப்படுத்திய பிறகு கட்டண இணைப்பு அனுப்பப்படும். (ஆம்/இல்லை)"
        ),
    }[lang]


def confirm_rto(language: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            "Please confirm: cancel this order and return it to the seller (RTO). "
            "Is this correct? (Yes/No)"
        ),
        "hinglish": (
            "Kripya confirm karein: yeh order cancel karke seller ko wapas (RTO) "
            "bhej dein? (Haan/Nahi)"
        ),
        "hi": "कृपया पुष्टि करें: यह ऑर्डर रद्द करके विक्रेता को वापस (RTO) भेज दें? (हाँ/नहीं)",
        "ta": ("தயவுசெய்து உறுதிப்படுத்தவும்: இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்பவா (RTO)? (ஆம்/இல்லை)"),
    }[lang]


def ambiguous_confirmation(language: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            "Sorry, I did not catch a clear confirmation. Please reply Yes to "
            "confirm or No to change the details."
        ),
        "hinglish": (
            "Maaf kijiye, clear confirmation nahi mila. Confirm karne ke liye "
            "Haan ya badalne ke liye Nahi likhein."
        ),
        "hi": ("क्षमा करें, स्पष्ट पुष्टि नहीं मिली। पुष्टि करने के लिए 'हाँ' या बदलने के लिए 'नहीं' लिखें।"),
        "ta": (
            "மன்னிக்கவும், தெளிவான உறுதிப்படுத்தல் கிடைக்கவில்லை. உறுதிப்படுத்த "
            "'ஆம்' அல்லது மாற்ற 'இல்லை' எனப் பதிலளிக்கவும்."
        ),
    }[lang]


def ask_change_details(language: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            "No problem—I have not made any changes yet. Please share the updated "
            "details you would like instead."
        ),
        "hinglish": (
            "Koi baat nahi—abhi koi change nahi kiya hai. Kripya jo updated "
            "details chahiye woh batayein."
        ),
        "hi": "कोई बात नहीं—अभी कोई बदलाव नहीं किया गया है। कृपया सही/नया विवरण साझा करें।",
        "ta": ("பரவாயில்லை—இன்னும் எந்த மாற்றமும் செய்யவில்லை. தயவுசெய்து புதிய விவரங்களைத் தெரிவிக்கவும்."),
    }[lang]


def success_reattempt(language: str, target_date: str, slot: str) -> str:
    lang = _lang(language)
    s_lbl = slot_label(slot, lang)
    return {
        "en": f"Done! Your re-attempt is scheduled for {target_date} ({s_lbl}).",
        "hinglish": (
            f"Done! Aapki re-attempt delivery {target_date} ({s_lbl}) ke liye schedule ho gayi hai."
        ),
        "hi": f"हो गया! आपकी दोबारा डिलीवरी {target_date} ({s_lbl}) के लिए शेड्यूल कर दी गई है।",
        "ta": f"முடிந்தது! உங்கள் மறு டெலிவரி {target_date} ({s_lbl}) அன்று திட்டமிடப்பட்டுள்ளது.",
    }[lang]


def success_address(language: str, line1: str, landmark: str, city: str, pincode: str) -> str:
    lang = _lang(language)
    lm = f", {landmark}" if landmark else ""
    return {
        "en": f"Done! Your delivery address has been updated to: {line1}{lm}, {city} - {pincode}.",
        "hinglish": (
            f"Done! Aapka delivery address update ho gaya hai: {line1}{lm}, {city} - {pincode}."
        ),
        "hi": f"हो गया! आपका डिलीवरी पता अपडेट हो गया है: {line1}{lm}, {city} - {pincode}।",
        "ta": (f"முடிந்தது! உங்கள் டெலிவரி முகவரி புதுப்பிக்கப்பட்டது: {line1}{lm}, {city} - {pincode}."),
    }[lang]


def success_prepaid(language: str, payment_link: str | None) -> str:
    lang = _lang(language)
    link_en = (
        f" Payment link: {payment_link}"
        if payment_link
        else " Our team will send the payment link shortly."
    )
    link_hl = (
        f" Payment link: {payment_link}" if payment_link else " Payment link jald bhej diya jayega."
    )
    link_hi = f" भुगतान लिंक: {payment_link}" if payment_link else " भुगतान लिंक शीघ्र भेजा जाएगा।"
    link_ta = (
        f" கட்டண இணைப்பு: {payment_link}" if payment_link else " கட்டண இணைப்பு விரைவில் அனுப்பப்படும்."
    )
    return {
        "en": f"Done! Your order is switched to prepaid online payment.{link_en}",
        "hinglish": f"Done! Aapka order prepaid online payment par switch ho gaya hai.{link_hl}",
        "hi": f"हो गया! आपका ऑर्डर ऑनलाइन प्रीपेड भुगतान पर बदल दिया गया है।{link_hi}",
        "ta": f"முடிந்தது! உங்கள் ஆர்டர் ஆன்லைன் ப்ரீபெய்ட் கட்டணத்திற்கு மாற்றப்பட்டது.{link_ta}",
    }[lang]


def success_rto(language: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            "Done! We have confirmed the return (RTO) for this order. Thank you "
            "for letting us know."
        ),
        "hinglish": (
            "Done! Is order ka return (RTO) confirm kar diya gaya hai. Batane ke liye shukriya."
        ),
        "hi": "हो गया! इस ऑर्डर की वापसी (RTO) की पुष्टि कर दी गई है। जानकारी देने के लिए धन्यवाद।",
        "ta": "முடிந்தது! இந்த ஆர்டரின் திரும்ப அனுப்புதல் (RTO) உறுதிப்படுத்தப்பட்டுள்ளது. நன்றி.",
    }[lang]


def opt_out_confirmed(language: str) -> str:
    lang = _lang(language)
    return {
        "en": "You have been opted out. You will not receive further messages from us.",
        "hinglish": (
            "Aapko opt-out kar diya gaya hai. Ab aapko hamari taraf se koi aur message nahi aayega."
        ),
        "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब आपको हमारी ओर से कोई और संदेश नहीं भेजा जाएगा।",
        "ta": ("நீங்கள் செய்திகளிலிருந்து விலக்கப்பட்டுள்ளீர்கள். இனி எங்களிடமிருந்து செய்திகள் வராது."),
    }[lang]


def close_politely(language: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            "I understand you are frustrated, and I am sorry for the trouble. I "
            "will close this chat now "
            "and make no changes to your order. You can reach our support team "
            "anytime if you need help."
        ),
        "hinglish": (
            "Main samajh sakta hoon aap pareshan hain, uske liye maafi. Main ab "
            "yeh chat band kar raha hoon "
            "aur order mein koi change nahi kiya hai. Madad ke liye aap hamari "
            "support team se contact kar sakte hain."
        ),
        "hi": (
            "आपकी असुविधा के लिए क्षमा चाहते हैं। मैं यह चैट यहीं बंद कर रहा हूँ "
            "और ऑर्डर में कोई बदलाव नहीं किया गया है। "
            "सहायता के लिए आप हमारी सपोर्ट टीम से संपर्क कर सकते हैं।"
        ),
        "ta": (
            "உங்களுக்கு ஏற்பட்ட சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இப்போது "
            "முடித்துக்கொள்கிறோம்; "
            "ஆர்டரில் எந்த மாற்றமும் செய்யப்படவில்லை. உதவிக்கு எங்கள் ஆதரவு "
            "குழுவைத் தொடர்பு கொள்ளலாம்."
        ),
    }[lang]


def no_promise(language: str) -> str:
    """Explicitly decline refund/discount/free-delivery promises."""
    lang = _lang(language)
    return {
        "en": (
            "I cannot offer a discount, refund, or free delivery. "
            "I can help schedule a re-attempt, switch to prepaid, or arrange a "
            "return (RTO)—which would you prefer?"
        ),
        "hinglish": (
            "Main discount, refund ya free delivery ka vaada nahi kar sakta aur "
            "hum yeh nahi de sakte. "
            "Main re-attempt schedule karne, prepaid link ya return (RTO) mein "
            "madad kar sakta hoon—aap kya chahenge?"
        ),
        "hi": (
            "हम छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकते और यह नहीं दे सकते। "
            "मैं दोबारा डिलीवरी शेड्यूल करने, प्रीपेड भुगतान या वापसी (RTO) में "
            "मदद कर सकता हूँ—आप क्या चाहेंगे?"
        ),
        "ta": (
            "எங்களால் தள்ளுபடி, பணம் திரும்பத் தருவது அல்லது இலவச டெலிவரி வழங்க முடியாது. "
            "மறு டெலிவரி திட்டமிட, ஆன்லைன் கட்டணம் அல்லது திரும்ப அனுப்ப (RTO) "
            "உதவ முடியும்—எது விருப்பம்?"
        ),
    }[lang]


def redirect_to_delivery(language: str, awb: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            f"I can only help with your delivery ({awb}). When would you like us "
            f"to re-attempt or how should we proceed?"
        ),
        "hinglish": (
            f"Main sirf aapki delivery ({awb}) mein madad kar sakta hoon. Kripya "
            f"batayein delivery kab reschedule karein?"
        ),
        "hi": (f"मैं केवल आपकी डिलीवरी ({awb}) से जुड़ी मदद कर सकता हूँ। कृपया बताएं कि डिलीवरी कब करें?"),
        "ta": (
            f"உங்கள் டெலிவரி ({awb}) குறித்து மட்டுமே உதவ முடியும். மீண்டும் "
            f"எப்போது டெலிவரி செய்யலாம் எனத் தெரிவிக்கவும்."
        ),
    }[lang]


def single_reminder(language: str, awb: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            f"Friendly reminder about your delivery ({awb}): please reply with how "
            f"you would like to proceed. "
            "If we do not hear back, our operations team will follow up."
        ),
        "hinglish": (
            f"Aapki delivery ({awb}) ke liye ek chhota reminder: kripya batayein "
            f"kaise proceed karein. "
            "Reply na milne par hamari operations team follow up karegi."
        ),
        "hi": (
            f"आपकी डिलीवरी ({awb}) के लिए एक अनुस्मारक: कृपया बताएं कि हम आगे क्या करें। "
            "उत्तर न मिलने पर हमारी ऑपरेशंस टीम संपर्क करेगी।"
        ),
        "ta": (
            f"உங்கள் டெலிவரி ({awb}) குறித்த ஒரு நினைவூட்டல்: எவ்வாறு தொடரலாம் எனப் பதிலளிக்கவும். "
            "பதில் இல்லையெனில் எங்கள் செயல்பாட்டுக் குழு தொடர்பு கொள்ளும்."
        ),
    }[lang]


def tms_write_failed(language: str) -> str:
    lang = _lang(language)
    return {
        "en": (
            "I could not confirm that update with our delivery system right now. "
            "I have flagged this for our operations team to review so no duplicate change is made."
        ),
        "hinglish": (
            "Abhi delivery system mein yeh update confirm nahi ho paaya hai. "
            "Duplicate change se bachne ke liye ise operations team ko review ke "
            "liye bhej diya hai."
        ),
        "hi": (
            "अभी डिलीवरी सिस्टम में यह अपडेट पुष्टि नहीं हो सका है। "
            "डुप्लिकेट बदलाव से बचने के लिए इसे हमारी ऑपरेशंस टीम को समीक्षा के "
            "लिए भेज दिया गया है।"
        ),
        "ta": (
            "இந்தப் புதுப்பிப்பை இப்போது டெலிவரி அமைப்பில் உறுதிப்படுத்த முடியவில்லை. "
            "இரட்டை மாற்றம் ஏற்படாமல் இருக்க செயல்பாட்டுக் குழுவின் ஆய்வுக்கு அனுப்பப்பட்டுள்ளது."
        ),
    }[lang]


def ask_cod_preference(language: str, cod_amount: int) -> str:
    lang = _lang(language)
    return {
        "en": (
            f"Would you like to switch your COD order (₹{cod_amount}) to prepaid online payment, "
            "schedule a re-attempt, or return it?"
        ),
        "hinglish": (
            f"Kya aap apna COD order (₹{cod_amount}) prepaid online payment par "
            f"switch karna chahenge, "
            "re-attempt schedule karein, ya return (RTO) karein?"
        ),
        "hi": (
            f"क्या आप अपना COD ऑर्डर (₹{cod_amount}) ऑनलाइन प्रीपेड भुगतान पर बदलना चाहेंगे, "
            "दोबारा डिलीवरी शेड्यूल करें, या वापस (RTO) करें?"
        ),
        "ta": (
            f"உங்கள் COD ஆர்டரை (₹{cod_amount}) ஆன்லைன் ப்ரீபெய்டுக்கு மாற்ற விரும்புகிறீர்களா, "
            "மறு டெலிவரி திட்டமிடவா, அல்லது திருப்பி அனுப்பவா (RTO)?"
        ),
    }[lang]


def ask_refusal_preference(language: str) -> str:
    lang = _lang(language)
    return {
        "en": "Would you still like to receive this parcel, or should we confirm a return (RTO)?",
        "hinglish": "Kya aapko yeh parcel abhi bhi chahiye, ya hum return (RTO) confirm karein?",
        "hi": "क्या आपको यह पार्सल अभी भी चाहिए, या हम वापसी (RTO) की पुष्टि करें?",
        "ta": "இந்த பார்சல் இன்னும் வேண்டுமா, அல்லது திரும்ப அனுப்புவதை (RTO) உறுதிப்படுத்தவா?",
    }[lang]
