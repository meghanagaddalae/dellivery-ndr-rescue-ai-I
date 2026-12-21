"""Coordinates safety, language, state and optional Gemini replies."""

from app.agent.gemini_provider import GeminiProvider
from app.agent.safety import detect_language
from app.agent.state_machine import AgentResult, ConversationStateMachine


class ConversationOrchestrator:
    """Apply agent controls before and after deterministic state processing."""

    def __init__(self) -> None:
        self.state_machine = ConversationStateMachine()
        self.gemini = GeminiProvider()

    def start(
        self,
        reason_code: str,
        language: str,
    ) -> AgentResult:
        if language not in {"english", "hindi", "hinglish", "tamil"}:
            language = "english"
        return self.state_machine.start(reason_code, language)

    async def process(
        self,
        *,
        reason_code: str,
        language: str,
        state: str,
        text: str,
        context: dict | None = None,
        human_takeover: bool = False,
    ) -> AgentResult:
        if human_takeover:
            return AgentResult(
                messages=["Automated agent paused while a human operator controls this conversation."],
                state=state,
                language=language,
                closed=False,
            )

        detected_language = detect_language(text)
        effective_language = (
            detected_language
            if detected_language in {"hindi", "tamil", "hinglish"}
            else language
        )
        result = self.state_machine.process(
            reason_code=reason_code,
            language=effective_language,
            state=state,
            text=text,
            context=context,
        )

        return result
