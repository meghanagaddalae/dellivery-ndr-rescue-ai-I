"""Optional Gemini-backed reply generation."""

from google import genai

from app.agent.safety import mask_pii
from app.config import get_settings


class GeminiProvider:
    """Generate short replies using masked conversation context."""

    def __init__(self, api_key: str | None = None) -> None:
        settings = get_settings()
        self.api_key = api_key or settings.gemini_api_key
        self.model = settings.gemini_model
        self._client = genai.Client(api_key=self.api_key) if self.api_key else None

    async def generate(
        self,
        *,
        language: str,
        reason_code: str,
        state: str,
        customer_text: str,
        system_prompt: str,
    ) -> str | None:
        if self._client is None:
            return None

        prompt = (
            f"{system_prompt}\n"
            f"Reason: {reason_code}\n"
            f"State: {state}\n"
            f"Language: {language}\n"
            f"Customer message: {mask_pii(customer_text)}\n"
            "Reply briefly and ask at most one required question."
        )

        try:
            response = await self._client.aio.models.generate_content(
                model=self.model,
                contents=prompt,
            )
            text = getattr(response, "text", None)
            return text.strip() if isinstance(text, str) and text.strip() else None
        except Exception:
            return None
