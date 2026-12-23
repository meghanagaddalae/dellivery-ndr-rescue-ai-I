"""Verify Gemini remains outside the deterministic response workflow."""

import asyncio
from types import SimpleNamespace

from app.agent.gemini_provider import GeminiProvider
from app.agent.orchestrator import ConversationOrchestrator


def test_normal_response_workflow_does_not_initialize_gemini(monkeypatch) -> None:
    def unexpected_initialization(self, *args, **kwargs) -> None:
        raise AssertionError("Normal conversation flow must not initialize Gemini")

    monkeypatch.setattr(GeminiProvider, "__init__", unexpected_initialization)

    result = asyncio.run(
        ConversationOrchestrator().process(
            reason_code="CUSTOMER_UNREACHABLE",
            language="english",
            state="collect_intent",
            text="Please re-attempt",
        )
    )

    assert result.state == "collect_slot"
    assert result.outcome_type is None
    assert result.messages


def test_gemini_provider_is_disabled_without_an_api_key(monkeypatch) -> None:
    import app.agent.gemini_provider as gemini_module

    monkeypatch.setattr(
        gemini_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_api_key=None, gemini_model="test-model"),
    )

    def unexpected_client(*args, **kwargs):
        raise AssertionError("Gemini client should not be created without a key")

    monkeypatch.setattr(gemini_module.genai, "Client", unexpected_client)
    provider = GeminiProvider()

    result = asyncio.run(
        provider.generate(
            language="english",
            reason_code="CUSTOMER_UNREACHABLE",
            state="collect_intent",
            customer_text="Please re-attempt",
            system_prompt="Respond briefly.",
        )
    )

    assert result is None
