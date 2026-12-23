"""Deterministic delivery recovery conversation state machine."""

import re
from dataclasses import dataclass
from typing import Any

from app.agent.safety import detect_abuse, detect_stop


@dataclass
class AgentResult:
    """Result of processing one customer message."""

    messages: list[str]
    state: str
    language: str
    outcome_type: str | None = None
    outcome_data: dict[str, Any] | None = None
    closed: bool = False
    opt_out: bool = False


class ConversationStateMachine:
    """Collect one permitted outcome without promising unavailable service."""

    def start(
        self,
        reason_code: str,
        language: str,
    ) -> AgentResult:
        normalized_reason = reason_code.upper()
        message = self._opening_message(normalized_reason, language)
        return AgentResult(
            messages=[message],
            state="collect_intent",
            language=language,
        )

    def process(
        self,
        *,
        reason_code: str,
        language: str,
        state: str,
        text: str,
        context: dict[str, Any] | None = None,
    ) -> AgentResult:
        context = context or {}
        normalized = text.strip()
        normalized_lower = normalized.lower()

        if detect_stop(normalized):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Understood. We will stop all automated messages.",
                    "Samajh gaya. Hum sab automated messages band kar denge.",
                    "Samajh gaya. Hum sab automatic messages band kar denge.",
                    "புரிந்தது. தானியங்கி செய்திகளை நிறுத்துவோம்.",
                )],
                state="closed",
                language=language,
                outcome_type="customer_opt_out",
                outcome_data={"opt_out": True},
                closed=True,
                opt_out=True,
            )

        if detect_abuse(normalized):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "We are sorry we could not help. This conversation is now closed.",
                    "Kshama karein, hum madad nahi kar paaye. Yeh conversation ab band hai.",
                    "Sorry, hum help nahi kar paaye. Yeh chat ab close hai.",
                    "உதவ முடியவில்லை என்பதற்கு வருந்துகிறோம். உரையாடல் முடிந்தது.",
                )],
                state="closed",
                language=language,
                outcome_type="abuse_closed",
                closed=True,
            )

        if state == "collect_intent":
            return self._collect_intent(reason_code, language, normalized_lower, normalized)

        if state == "collect_slot":
            return self._collect_slot(language, normalized_lower, normalized)

        if state == "collect_address":
            return self._collect_address(language, context, normalized)

        if state == "collect_address_pincode":
            return self._collect_address_pincode(language, context, normalized)

        if state == "collect_city":
            return self._collect_city(language, context, normalized)

        if state == "collect_landmark":
            return self._collect_landmark(language, context, normalized)

        if state == "confirm_address":
            return self._confirm_address(language, context, normalized)

        if state == "collect_rto_confirmation":
            if self._is_affirmative(normalized_lower):
                return AgentResult(
                    messages=[self._localized(
                        language,
                        "Confirmed. We will record the refusal and proceed with RTO.",
                        "Confirmed. Hum aapki refusal record karenge aur RTO aage badhayenge.",
                        "Confirmed. Hum aapki refusal record karke RTO aage badhayenge.",
                        "உறுதியாகப்பட்டது. மறுப்பை பதிவு செய்து RTO தொடரப்படும்.",
                    )],
                    state="closed",
                    language=language,
                    outcome_type="rto_confirmed",
                    outcome_data={"reason": "Customer refused delivery"},
                    closed=True,
                )
            if self._is_negative(normalized_lower):
                return self.start(reason_code, language)

            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please reply yes to confirm RTO or no to reconsider.",
                    "RTO confirm karne ke liye haan, ya reconsider karne ke liye nahi likhein.",
                    "RTO confirm karne ke liye yes, ya reconsider karne ke liye no likhein.",
                    "RTO உறுதிப்படுத்த ஆம் அல்லது reconsider செய்ய இல்லை என பதிலளிக்கவும்.",
                )],
                state="collect_rto_confirmation",
                language=language,
            )

        if state == "collect_payment":
            if self._is_affirmative(normalized_lower):
                return AgentResult(
                    messages=[self._localized(
                        language,
                        "I will request a prepaid payment link if this shipment is eligible.",
                        "Agar shipment eligible hai to main prepaid payment link request karunga.",
                        "Shipment eligible hua to prepaid payment link request karunga.",
                        "இந்த shipment தகுதியானதாக இருந்தால் முன்பணம் செலுத்தும் இணைப்பைக் கோருவேன்.",
                    )],
                    state="closed",
                    language=language,
                    outcome_type="switch_prepaid",
                    outcome_data={"payment_mode": "prepaid"},
                    closed=True,
                )
            if self._is_negative(normalized_lower):
                return self.start(reason_code, language)

            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please reply yes or no.",
                    "Kripya haan ya nahi mein jawab dein.",
                    "Please yes ya no mein reply karein.",
                    "ஆம் அல்லது இல்லை என பதிலளிக்கவும்.",
                )],
                state="collect_payment",
                language=language,
            )

        return AgentResult(
            messages=[self._localized(
                language,
                "Could you please clarify whether you want a re-attempt, address correction, or RTO?",
                "Kripya batayein ki aap re-attempt, address correction ya RTO mein se kya chahte hain.",
                "Please batayein re-attempt, address correction, ya RTO kya chahiye.",
                "மீண்டும் முயற்சி, முகவரி மாற்றம் அல்லது RTO எது என்று தெரியப்படுத்துங்கள்.",
            )],
            state="collect_intent",
            language=language,
        )

    def _collect_intent(
        self,
        reason_code: str,
        language: str,
        normalized_lower: str,
        original: str,
    ) -> AgentResult:
        if any(word in normalized_lower for word in ("rto", "refuse", "don't want", "nahi chahiye", "refund")):
            if "refund" in normalized_lower:
                return AgentResult(
                    messages=[self._localized(
                        language,
                        "I cannot promise or arrange a refund here.",
                        "Main refund promise ya arrange nahi kar sakta.",
                        "Main refund promise ya arrange nahi kar sakta.",
                        "நான் இங்கு பணத்தைத் திரும்பப் பெறுவதாக உறுதியளிக்க முடியாது.",
                    )],
                    state="collect_intent",
                    language=language,
                )
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please confirm yes if you want the shipment returned as RTO.",
                    "Agar shipment RTO karwana hai to haan likhein.",
                    "Agar shipment RTO karwana hai to yes likhein.",
                    "குப்பை RTO செய்ய ஆம் என உறுதிப்படுத்துங்கள்.",
                )],
                state="collect_rto_confirmation",
                language=language,
            )

        if any(word in normalized_lower for word in ("address", "pincode", "landmark", "wrong address", "change")):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please send the complete corrected address.",
                    "Kripya naya complete address bhejein.",
                    "Please corrected complete address bhejo.",
                    "சரியான முழு முகவரியை அனுப்புங்கள்.",
                )],
                state="collect_address",
                language=language,
            )

        if any(word in normalized_lower for word in ("prepaid", "payment", "pay")):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Would you like to switch this shipment to prepaid, if permitted?",
                    "Agar permitted ho to kya aap prepaid switch karna chahenge?",
                    "Permitted ho to prepaid switch karna hai?",
                    "அனுமதிக்கப்பட்டால் முன்பணம் முறைக்கு மாற்ற விரும்புகிறீர்களா?",
                )],
                state="collect_payment",
                language=language,
            )

        if any(word in normalized_lower for word in (
            "yes",
            "re-attempt",
            "reattempt",
            "delivery",
            "haan",
            "available",
            "फिर से डिलीवरी",
            "दोबारा डिलीवरी",
            "फिर से भेजें",
            "दोबारा भेजें",
        )):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Which slot works: morning, afternoon or evening?",
                    "Kaunsa slot chalega: subah, dopahar ya shaam?",
                    "Kon sa slot chalega: morning, afternoon ya evening?",
                    "எந்த நேரம் சரி: காலை, மதியம் அல்லது மாலை?",
                )],
                state="collect_slot",
                language=language,
            )

        if reason_code.upper() in {"INCORRECT_ADDRESS", "ADDRESS"}:
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please send the complete corrected address.",
                    "Kripya sahi complete address bhejein.",
                    "Please complete corrected address bhejo.",
                    "சரியான முழு முகவரியை அனுப்புங்கள்.",
                )],
                state="collect_address",
                language=language,
            )

        return AgentResult(
            messages=[self._localized(
                language,
                "Please choose: re-attempt, correct address, switch prepaid, or RTO.",
                "Kripya chunein: re-attempt, address correction, prepaid ya RTO.",
                "Choose karo: re-attempt, address change, prepaid, ya RTO.",
                "மீண்டும் முயற்சி, முகவரி மாற்றம், முன்பணம் அல்லது RTO தேர்வு செய்யுங்கள்.",
            )],
            state="collect_intent",
            language=language,
        )

    def _collect_slot(
        self,
        language: str,
        normalized_lower: str,
        original: str,
    ) -> AgentResult:
        slot = None
        if any(word in normalized_lower for word in (
            "morning",
            "subah",
            "savere",
            "सुबह",
            "காலை",
        )):
            slot = "morning"
        elif any(word in normalized_lower for word in (
            "afternoon",
            "dopahar",
            "मध्य",
            "दोपहर",
            "மதியம்",
        )):
            slot = "afternoon"
        elif any(word in normalized_lower for word in (
            "evening",
            "shaam",
            "saanjh",
            "शाम",
            "மாலை",
        )):
            slot = "evening"

        if slot is None:
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please choose morning, afternoon or evening.",
                    "Subah, dopahar ya shaam mein se ek batayein.",
                    "Morning, afternoon ya evening mein se ek bolo.",
                    "காலை, மதியம் அல்லது மாலை என ஒரு தேர்வு சொல்லுங்கள்.",
                )],
                state="collect_slot",
                language=language,
            )

        return AgentResult(
            messages=[self._localized(
                language,
                f"Confirmed. {slot.title()} is recorded as your preferred slot.",
                f"Confirmed. {slot} ko preferred slot ke liye record kiya gaya.",
                f"Confirmed. {slot} preferred slot ke liye record hua.",
                f"உறுதியாகப்பட்டது. {slot} விருப்ப நேரமாக பதிவு செய்யப்படும்.",
            )],
            state="closed",
            language=language,
            outcome_type="reattempt_scheduled",
            outcome_data={"slot": slot},
            closed=True,
        )

    def _collect_address(
        self,
        language: str,
        context: dict[str, Any],
        normalized: str,
    ) -> AgentResult:
        context["line1"] = normalized
        return AgentResult(
            messages=[self._localized(
                language,
                "Please send the 6-digit delivery pincode.",
                "Kripya 6-digit delivery pincode bhejein.",
                "6-digit delivery pincode bhejo.",
                "6 இலக்க டெலிவரி பின்கோடை அனுப்புங்கள்.",
            )],
            state="collect_address_pincode",
            language=language,
            outcome_data={"line1": normalized},
        )

    def _collect_address_pincode(
        self,
        language: str,
        context: dict[str, Any],
        normalized: str,
    ) -> AgentResult:
        pincode = self.extract_pincode(normalized)
        if pincode is None:
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please send a valid 6-digit pincode.",
                    "Kripya valid 6-digit pincode bhejein.",
                    "Valid 6-digit pincode bhejo.",
                    "சரியான 6 இலக்க பின்கோடை அனுப்புங்கள்.",
                )],
                state="collect_address_pincode",
                language=language,
                outcome_data=context,
            )

        context["pincode"] = pincode
        return AgentResult(
            messages=[self._localized(
                language,
                "Please provide the city for this corrected address.",
                "Kripya is corrected address ka city batayein.",
                "Corrected address ka city batayein.",
                "திருத்தப்பட்ட முகவரிக்கான நகரத்தைத் தெரிவிக்கவும்.",
            )],
            state="collect_city",
            language=language,
            outcome_data=context,
        )

    @staticmethod
    def extract_pincode(text: str) -> str | None:
        match = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
        return match.group(1) if match is not None else None

    def _collect_city(
        self,
        language: str,
        context: dict[str, Any],
        normalized: str,
    ) -> AgentResult:
        if not normalized:
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please provide the city for this corrected address.",
                    "Kripya is corrected address ka city batayein.",
                    "Corrected address ka city batayein.",
                    "திருத்தப்பட்ட முகவரிக்கான நகரத்தைத் தெரிவிக்கவும்.",
                )],
                state="collect_city",
                language=language,
                outcome_data=context,
            )

        context["city"] = normalized
        if context.get("landmark"):
            return self._address_confirmation(language, context)

        return AgentResult(
            messages=[self._localized(
                language,
                "Please send a nearby landmark.",
                "Kripya paas ka nearby landmark bhejein.",
                "Nearby landmark bhejo.",
                "அருகிலுள்ள அடையாளத்தை அனுப்புங்கள்.",
            )],
            state="collect_landmark",
            language=language,
            outcome_data=context,
        )

    def _collect_landmark(
        self,
        language: str,
        context: dict[str, Any],
        normalized: str,
    ) -> AgentResult:
        if not normalized:
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please send a nearby landmark.",
                    "Kripya paas ka nearby landmark bhejein.",
                    "Nearby landmark bhejo.",
                    "அருகிலுள்ள அடையாளத்தை அனுப்புங்கள்.",
                )],
                state="collect_landmark",
                language=language,
                outcome_data=context,
            )

        context["landmark"] = normalized
        if not context.get("city"):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please provide the city for this corrected address.",
                    "Kripya is corrected address ka city batayein.",
                    "Corrected address ka city batayein.",
                    "திருத்தப்பட்ட முகவரிக்கான நகரத்தைத் தெரிவிக்கவும்.",
                )],
                state="collect_city",
                language=language,
                outcome_data=context,
            )

        return self._address_confirmation(language, context)

    def _address_confirmation(
        self,
        language: str,
        context: dict[str, Any],
    ) -> AgentResult:
        if not all(
            isinstance(context.get(field), str) and context[field].strip()
            for field in ("line1", "pincode", "city", "landmark")
        ):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Please resend the corrected address details.",
                    "Kripya corrected address ki details dobara bhejein.",
                    "Corrected address details dobara bhejein.",
                    "திருத்தப்பட்ட முகவரி விவரங்களை மீண்டும் அனுப்புங்கள்.",
                )],
                state="collect_address",
                language=language,
                outcome_data=context,
            )

        message = self._localized(
            language,
            (
                "Please confirm this corrected address: {line1}; Pincode: "
                "{pincode}; City: {city}; Landmark: {landmark}. Reply yes to "
                "submit it, or no to correct it."
            ),
            (
                "Is corrected address ki pushti karein: {line1}; Pincode: "
                "{pincode}; City: {city}; Landmark: {landmark}. Submit karne "
                "ke liye haan, ya sudharne ke liye nahi likhein."
            ),
            (
                "Corrected address confirm karein: {line1}; Pincode: "
                "{pincode}; City: {city}; Landmark: {landmark}. Submit ke "
                "liye haan, ya correction ke liye nahi likhein."
            ),
            (
                "இந்த திருத்தப்பட்ட முகவரியை உறுதிப்படுத்தவும்: {line1}; "
                "அஞ்சல் குறியீடு: {pincode}; நகரம்: {city}; அடையாளம்: "
                "{landmark}. அனுப்ப ஆம் அல்லது திருத்த இல்லை என பதிலளிக்கவும்."
            ),
        ).format(
            line1=context["line1"],
            pincode=context["pincode"],
            city=context["city"],
            landmark=context["landmark"],
        )
        return AgentResult(
            messages=[message],
            state="confirm_address",
            language=language,
        )

    def _confirm_address(
        self,
        language: str,
        context: dict[str, Any],
        normalized: str,
    ) -> AgentResult:
        normalized_lower = normalized.lower().strip()
        if self._is_address_rejection(normalized_lower):
            for field in ("line1", "pincode", "city", "landmark"):
                context.pop(field, None)
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Let's correct it. Please send the complete corrected address.",
                    "Chaliye ise sudharte hain. Kripya poora corrected address bhejein.",
                    "Chaliye correct karte hain. Poora corrected address bhejein.",
                    "சரி செய்வோம். முழுமையான திருத்தப்பட்ட முகவரியை அனுப்புங்கள்.",
                )],
                state="collect_address",
                language=language,
                outcome_data=context,
            )

        if self._is_explicit_address_confirmation(normalized_lower):
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Thank you. I will submit this corrected address.",
                    "Dhanyavaad. Main yeh corrected address submit karunga.",
                    "Thanks. Main yeh corrected address submit karunga.",
                    "நன்றி. இந்த திருத்தப்பட்ட முகவரியை சமர்ப்பிக்கிறேன்.",
                )],
                state="closed",
                language=language,
                outcome_type="address_updated",
                outcome_data={
                    field: context[field]
                    for field in ("line1", "pincode", "city", "landmark")
                },
                closed=True,
            )

        if self._is_address_correction(normalized_lower):
            for field in ("line1", "pincode", "city", "landmark"):
                context.pop(field, None)
            return AgentResult(
                messages=[self._localized(
                    language,
                    "Let's correct it. Please send the complete corrected address.",
                    "Chaliye ise sudharte hain. Kripya poora corrected address bhejein.",
                    "Chaliye correct karte hain. Poora corrected address bhejein.",
                    "சரி செய்வோம். முழுமையான திருத்தப்பட்ட முகவரியை அனுப்புங்கள்.",
                )],
                state="collect_address",
                language=language,
                outcome_data=context,
            )

        return self._address_confirmation(language, context)

    @staticmethod
    def _is_address_correction(text: str) -> bool:
        return any(
            word in text
            for word in ("correct", "change", "edit", "wrong", "incorrect")
        )

    @staticmethod
    def _is_address_rejection(text: str) -> bool:
        return bool(
            re.search(r"\b(?:no|nahi|nahin|cancel)\b", text)
            or "இல்லை" in text
        )

    @staticmethod
    def _is_explicit_address_confirmation(text: str) -> bool:
        normalized = text.strip().rstrip(".!?").strip()
        return normalized in {
            "yes",
            "yes please",
            "yes, confirm",
            "yes confirm",
            "yes, that is correct",
            "yes that is correct",
            "yes, this is correct",
            "yes, that's correct",
            "that's correct",
            "that is correct",
            "confirm",
            "confirm it",
            "i confirm",
            "confirmed",
            "haan",
            "haan, confirm",
            "sure",
            "ஆம்",
        }

    @staticmethod
    def _is_affirmative(text: str) -> bool:
        return any(word in text for word in (
            "yes", "haan", "ha ", "ha,", "sure", "confirm", "ஆம்",
        ))

    @staticmethod
    def _is_negative(text: str) -> bool:
        return any(word in text for word in (
            "no", "nahi", "nahin", "cancel", "இல்லை",
        ))

    @staticmethod
    def _localized(
        language: str,
        english: str,
        hindi: str,
        hinglish: str,
        tamil: str,
    ) -> str:
        return {
            "hindi": hindi,
            "hinglish": hinglish,
            "tamil": tamil,
            "english": english,
        }.get(language, english)

    def _opening_message(self, reason_code: str, language: str) -> str:
        reason = reason_code.lower()
        if "address" in reason:
            return self._localized(
                language,
                "The address for this delivery needs correction. Please send the complete new address.",
                "Is delivery ka address sahi karna hai. Kripya pura naya address bhejein.",
                "Is delivery ka address change karna hai. Pura new address bhejo.",
                "இந்த டெலிவரி முகவரி மாற்ற வேண்டும். முழு புதிய முகவரியை அனுப்புங்கள்.",
            )
        if "refuse" in reason:
            return self._localized(
                language,
                "I understand the delivery was refused. Would you like to re-attempt it or confirm RTO?",
                "Samajh gaya ki delivery refuse hui. Re-attempt ya RTO confirm karna hai?",
                "Delivery refuse hui. Re-attempt ya RTO, kya karna hai?",
                "டெலிவரி மறுக்கப்பட்டது. மீண்டும் முயற்சி அல்லது RTO உறுதிப்படுத்த விரும்புகிறீர்களா?",
            )
        if "unreachable" in reason or "phone" in reason:
            return self._localized(
                language,
                "We could not reach you. Would you like us to re-attempt the delivery, correct the address, or confirm RTO?",
                "Hum aapse contact nahi kar paaye. Re-attempt, address correction ya RTO mein se kya chahiye?",
                "Aapse contact nahi hua. Re-attempt, address change, ya RTO?",
                "உங்களை தொடர்பு கொள்ள முடியவில்லை. மீண்டும் முயற்சி, முகவரி மாற்றம் அல்லது RTO எது?",
            )
        if "did not" in reason or "not order" in reason:
            return self._localized(
                language,
                "You said you did not place this order. Please confirm if you want RTO or a re-attempt.",
                "Aapne kaha aapne order nahi kiya. RTO ya re-attempt, kya chahiye?",
                "Aapne order nahi kiya bola. RTO ya re-attempt?",
                "நீங்கள் ஆர்டர் செய்யவில்லை என்றீர்கள். RTO அல்லது மீண்டும் முயற்சி எது?",
            )
        return self._localized(
            language,
            "We are contacting you about the failed delivery. Would you like a re-attempt, address correction, prepaid change, or RTO?",
            "Hum failed delivery ke baare mein baat kar rahe hain. Re-attempt, address correction, prepaid ya RTO?",
            "Failed delivery ke liye baat kar rahe hain. Re-attempt, address change, prepaid, ya RTO?",
            "டெலிவரி தோல்வி பற்றி பேசுகிறோம். மீண்டும் முயற்சி, முகவரி மாற்றம், முன்பணம் அல்லது RTO எது?",
        )
