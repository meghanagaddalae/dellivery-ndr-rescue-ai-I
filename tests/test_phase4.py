"""Phase 4 conversation safety and state-machine tests."""

from datetime import datetime, timedelta, timezone

from app.agent.orchestrator import ConversationOrchestrator
from app.agent.safety import (
    detect_language,
    detect_stop,
    detect_abuse,
    mask_pii,
)
from app.agent.state_machine import ConversationStateMachine
from app.services.reminder_service import ReminderPolicy


def test_supported_language_detection() -> None:
    assert detect_language("Yes, I want re-attempt") == "english"
    assert detect_language("I want to correct my address") == "english"
    assert detect_language("Haan, address badalna hai") == "hinglish"
    assert detect_language("हां, कल delivery चाहिए") == "hindi"
    assert detect_language("ஆம், மாலை டெலிவரி வேண்டும்") == "tamil"


def test_pii_masking_and_stop_detection() -> None:
    masked = mask_pii(
        "My phone is 9876543210, AWB ABC123456789 and pincode 560001"
    )

    assert "9876543210" not in masked
    assert "560001" not in masked
    assert "[PHONE]" in masked
    assert "[PINCODE]" in masked
    assert detect_stop("Please unsubscribe")
    assert detect_stop("STOP")
    assert detect_stop("நிறுத்துங்கள்")


def test_abuse_closes_conversation() -> None:
    result = __import__(
        "asyncio"
    ).run(
        ConversationOrchestrator().process(
            reason_code="CUSTOMER_UNREACHABLE",
            language="english",
            state="collect_intent",
            text="you are an idiot",
        )
    )

    assert result.closed is True
    assert result.state == "closed"
    assert "closed" in result.messages[0].lower()


def test_address_collection_collects_pincode_and_landmark() -> None:
    orchestrator = ConversationOrchestrator()

    address = __import__("asyncio").run(
        orchestrator.process(
            reason_code="INCORRECT_ADDRESS",
            language="english",
            state="collect_intent",
            text="I want to correct my address",
        )
    )
    assert address.state == "collect_address"

    line1 = __import__("asyncio").run(
        orchestrator.process(
            reason_code="INCORRECT_ADDRESS",
            language="english",
            state="collect_address",
            text="42 Lake Road",
        )
    )
    assert line1.state == "collect_address_pincode"

    pincode = __import__("asyncio").run(
        orchestrator.process(
            reason_code="INCORRECT_ADDRESS",
            language="english",
            state="collect_address_pincode",
            text="560001",
            context={"line1": "42 Lake Road"},
        )
    )
    assert pincode.state == "collect_city"

    city = __import__("asyncio").run(
        orchestrator.process(
            reason_code="INCORRECT_ADDRESS",
            language="english",
            state="collect_city",
            text="Mumbai",
            context={
                "line1": "42 Lake Road",
                "pincode": "560001",
            },
        )
    )
    assert city.state == "collect_landmark"

    final = __import__("asyncio").run(
        orchestrator.process(
            reason_code="INCORRECT_ADDRESS",
            language="english",
            state="collect_landmark",
            text="Near Lake Park",
            context={
                "line1": "42 Lake Road",
                "pincode": "560001",
                "city": "Mumbai",
            },
        )
    )
    assert final.state == "confirm_address"
    assert final.outcome_type is None
    assert all(
        value in final.messages[0]
        for value in ("42 Lake Road", "560001", "Mumbai", "Near Lake Park")
    )

    confirmed = __import__("asyncio").run(
        orchestrator.process(
            reason_code="INCORRECT_ADDRESS",
            language="english",
            state="confirm_address",
            text="yes",
            context={
                "line1": "42 Lake Road",
                "pincode": "560001",
                "city": "Mumbai",
                "landmark": "Near Lake Park",
            },
        )
    )
    assert confirmed.closed is True
    assert confirmed.outcome_type == "address_updated"
    assert confirmed.outcome_data == {
        "line1": "42 Lake Road",
        "pincode": "560001",
        "city": "Mumbai",
        "landmark": "Near Lake Park",
    }


def test_invalid_address_pincode_stays_in_collection_state() -> None:
    result = __import__("asyncio").run(
        ConversationOrchestrator().process(
            reason_code="INCORRECT_ADDRESS",
            language="english",
            state="collect_address_pincode",
            text="12345",
            context={"line1": "42 Lake Road"},
        )
    )

    assert result.state == "collect_address_pincode"
    assert result.outcome_data == {"line1": "42 Lake Road"}
    assert "valid 6-digit pincode" in result.messages[0]


def test_rejecting_address_confirmation_restarts_address_collection() -> None:
    from app.agent.state_machine import ConversationStateMachine

    context = {
        "line1": "42 Lake Road",
        "pincode": "560001",
        "city": "Mumbai",
        "landmark": "Near Lake Park",
    }
    machine = ConversationStateMachine()

    rejected = machine.process(
        reason_code="INCORRECT_ADDRESS",
        language="english",
        state="confirm_address",
        text="no",
        context=context,
    )

    assert rejected.state == "collect_address"
    assert rejected.outcome_type is None
    assert not set(context).intersection(
        {"line1", "pincode", "city", "landmark"}
    )

    correction = machine.process(
        reason_code="INCORRECT_ADDRESS",
        language="english",
        state="collect_address",
        text="24 New Road",
        context=context,
    )
    assert correction.state == "collect_address_pincode"
    assert correction.outcome_data == {"line1": "24 New Road"}


def test_reattempt_and_rto_outcomes() -> None:
    orchestrator = ConversationOrchestrator()

    slot_prompt = __import__("asyncio").run(
        orchestrator.process(
            reason_code="CUSTOMER_UNREACHABLE",
            language="english",
            state="collect_intent",
            text="please re-attempt",
        )
    )
    assert slot_prompt.state == "collect_slot"

    scheduled = __import__("asyncio").run(
        orchestrator.process(
            reason_code="CUSTOMER_UNREACHABLE",
            language="english",
            state="collect_slot",
            text="evening",
        )
    )
    assert scheduled.closed is True
    assert scheduled.outcome_type == "reattempt_scheduled"
    assert scheduled.outcome_data["slot"] == "evening"

    rto_prompt = __import__("asyncio").run(
        orchestrator.process(
            reason_code="CUSTOMER_REFUSED",
            language="english",
            state="collect_intent",
            text="I want RTO",
        )
    )
    assert rto_prompt.state == "collect_rto_confirmation"

    rto = __import__("asyncio").run(
        orchestrator.process(
            reason_code="CUSTOMER_REFUSED",
            language="english",
            state="collect_rto_confirmation",
            text="yes",
        )
    )
    assert rto.closed is True
    assert rto.outcome_type == "rto_confirmed"


def test_hindi_devanagari_reattempt_and_evening_slot() -> None:
    machine = ConversationStateMachine()
    request = machine.process(
        reason_code="CUSTOMER_UNREACHABLE",
        language="hindi",
        state="collect_intent",
        text="हाँ, फिर से डिलीवरी भेजें",
    )

    assert request.state == "collect_slot"
    assert request.outcome_type is None

    slot = machine.process(
        reason_code="CUSTOMER_UNREACHABLE",
        language="hindi",
        state=request.state,
        text="शाम",
    )

    assert slot.state == "closed"
    assert slot.outcome_type == "reattempt_scheduled"
    assert slot.outcome_data == {"slot": "evening"}

    unsupported = machine.process(
        reason_code="CUSTOMER_UNREACHABLE",
        language="hindi",
        state="collect_intent",
        text="क्या मुझे छूट मिल सकती है?",
    )
    assert unsupported.state == "collect_intent"
    assert unsupported.outcome_type is None


def test_stop_prevents_opt_out_and_abusive_messages() -> None:
    result = __import__("asyncio").run(
        ConversationOrchestrator().process(
            reason_code="CUSTOMER_UNREACHABLE",
            language="hindi",
            state="collect_intent",
            text="STOP",
        )
    )

    assert result.opt_out is True
    assert result.closed is True
    assert detect_abuse("This is stupid") is True


def test_human_takeover_pauses_agent() -> None:
    result = __import__("asyncio").run(
        ConversationOrchestrator().process(
            reason_code="CUSTOMER_UNREACHABLE",
            language="english",
            state="collect_intent",
            text="please re-attempt",
            human_takeover=True,
        )
    )

    assert result.state == "collect_intent"
    assert "paused" in result.messages[0].lower()


def test_reminder_is_sent_at_most_once_and_respects_controls() -> None:
    policy = ReminderPolicy(delay_seconds=3600)
    last_message = datetime.now(timezone.utc) - timedelta(seconds=3600)

    assert policy.should_remind(
        reminder_sent=False,
        human_takeover=False,
        opt_out=False,
        closed=False,
        last_customer_message_at=last_message,
    ) is True

    assert policy.should_remind(
        reminder_sent=True,
        human_takeover=False,
        opt_out=False,
        closed=False,
        last_customer_message_at=last_message,
    ) is False

    assert policy.should_remind(
        reminder_sent=False,
        human_takeover=True,
        opt_out=False,
        closed=False,
        last_customer_message_at=last_message,
    ) is False
