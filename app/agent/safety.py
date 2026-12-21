"""Safety checks and PII masking for the conversation agent."""

import re


PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+91[-\s]?)?[6-9]\d{9}(?!\d)")
AWB_PATTERN = re.compile(r"\b[A-Z0-9]{8,30}\b", re.IGNORECASE)
PINCODE_PATTERN = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
STOP_WORDS = {
    "stop",
    "unsubscribe",
    "don't message",
    "dont message",
    "do not message",
    "रुक",
    "रुको",
    "बंद करो",
    "நிறுத்து",
    "நிறுத்துங்கள்",
}
ABUSIVE_PATTERNS = (
    r"\b(damn|idiot|stupid|bastard|fuck|shit|scam|fraud)\b",
    r"(चुतिया|मूर्ख|गधा|बेवकूफ|harami)",
    r"(வேஸ்ட்|கேவலம்|முட்டாள்)",
)


def mask_pii(text: str) -> str:
    """Mask phone, AWB and pincode values before logging or LLM prompts."""

    masked = PHONE_PATTERN.sub("[PHONE]", text)
    masked = PINCODE_PATTERN.sub("[PINCODE]", masked)

    return AWB_PATTERN.sub(
        lambda match: (
            f"{match.group(0)[:3]}***"
            if len(match.group(0)) >= 8
            else "[AWB]"
        ),
        masked,
    )


def detect_stop(text: str) -> bool:
    normalized = text.lower().strip()
    return any(word in normalized for word in STOP_WORDS)


def detect_abuse(text: str) -> bool:
    normalized = text.lower()
    return any(re.search(pattern, normalized) for pattern in ABUSIVE_PATTERNS)


def detect_language(text: str) -> str:
    """Detect one of the four supported language modes."""

    if re.search(r"[ऀ-\uD7FF]", text):
        devanagari = re.search(r"[\u0900-\u097F]", text)
        if devanagari:
            return "hindi"

    if re.search(r"[\u0B80-\u0BFF]", text):
        return "tamil"

    normalized = text.lower()
    hinglish_markers = (
        "haan",
        "nahi",
        "bilkul",
        "karo",
        "karna",
        "ghar",
        "kal",
        "pakka",
    )
    if any(marker in normalized for marker in hinglish_markers):
        return "hinglish"

    return "english"
