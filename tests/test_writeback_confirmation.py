"""Conversation persistence tests for verified TMS write-backs."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
import app.services.conversation_service as conversation_service_module
from app.database import Base
from app.integrations.tms_client import (
    TMSAuthenticationError,
    TMSWriteUncertainError,
)
from app.models.conversation import Conversation, ConversationMessage
from app.models.outcome import StructuredOutcome
from app.models.safety import CustomerOptOut
from app.models.shipment import Shipment
from app.models.timeline import IdempotencyRecord, ShipmentTimeline
from app.services.conversation_service import ConversationService
from app.services.tms_writeback_service import (
    TMSWritebackFailure,
    TMSWritebackService,
)


@pytest.fixture(autouse=True)
def approved_test_payment_host(monkeypatch):
    monkeypatch.setattr(
        conversation_service_module,
        "get_settings",
        lambda: SimpleNamespace(
            payment_link_allowed_hosts=["payments.example.test"]
        ),
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://payments.example.test/pay/123",
            "https://payments.example.test/pay/123",
        ),
        (
            "https://PAYMENTS.EXAMPLE.TEST/pay/123",
            "https://PAYMENTS.EXAMPLE.TEST/pay/123",
        ),
        ("http://payments.example.test/pay/123", None),
        ("https://payments.example.test.evil.test/pay/123", None),
        ("https://payments.example.test@evil.test/pay/123", None),
        ("https://payments.example.test:444/pay/123", None),
        ("https://payments.example.test:bad/pay/123", None),
    ],
)
def test_payment_url_requires_https_and_exact_approved_host(
    url: str,
    expected: str | None,
) -> None:
    result = ConversationService._extract_payment_url(
        {"event": "PAYMENT_LINK_SENT", "detail": url},
        ["payments.example.test"],
    )

    assert result == expected


def test_payment_url_fails_closed_without_approved_hosts() -> None:
    result = ConversationService._extract_payment_url(
        {
            "event": "PAYMENT_LINK_SENT",
            "detail": "https://payments.example.test/pay/123",
        },
        [],
    )

    assert result is None


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'writeback-confirmation.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    yield factory
    engine.dispose()


class FakeTMS:
    def __init__(
        self,
        mode="success",
        *,
        pincode_response=None,
        pincode_error=None,
        payment_response=None,
    ):
        self.mode = mode
        self.pincode_response = pincode_response
        self.pincode_error = pincode_error
        self.payment_response = payment_response
        self.pincode_calls = []
        self.shipment_state = {"status": "ndr"}
        self.write_keys = []
        self.payment_calls = []
        self.address_calls = []
        self.read_count = 0
        self.opt_out_calls = 0
        self.before_write = None
        self.get_shipment_hook = None

    async def get_shipment(self, awb):
        self.read_count += 1
        if self.get_shipment_hook is not None:
            await self.get_shipment_hook()
        return {"awb": awb, **self.shipment_state}

    async def get_pincode(self, pincode):
        self.pincode_calls.append(pincode)
        if self.pincode_error is not None:
            raise self.pincode_error
        if self.pincode_response is not None:
            return self.pincode_response
        return {
            "pincode": pincode,
            "valid": True,
            "serviceable": True,
        }

    async def schedule_reattempt(
        self,
        awb,
        date,
        slot,
        note,
        *,
        idempotency_key=None,
    ):
        self.write_keys.append(idempotency_key)
        if self.before_write is not None:
            self.before_write()

        if self.mode == "definite_failure":
            raise TMSAuthenticationError(
                "TMS authentication failed",
                status_code=401,
            )
        if self.mode == "lost_response":
            self.shipment_state = {"status": "reattempt_scheduled"}
            raise TMSWriteUncertainError(
                "Write response was lost",
                status_code=500,
            )
        if self.mode == "retry_same_key" and len(self.write_keys) == 1:
            raise TMSWriteUncertainError(
                "Write response was lost",
                status_code=500,
            )

        self.shipment_state = {"status": "reattempt_scheduled"}
        return {"verified": True, "state": self.shipment_state}

    async def opt_out(self, awb, *, idempotency_key=None):
        self.opt_out_calls += 1
        self.write_keys.append(idempotency_key)
        if self.before_write is not None:
            self.before_write()
        self.shipment_state = {"status": "ndr", "opted_out": True}
        return {"verified": True, "state": self.shipment_state}

    async def set_payment_mode(
        self,
        awb,
        *,
        mode,
        idempotency_key=None,
    ):
        self.write_keys.append(idempotency_key)
        self.payment_calls.append(
            {
                "awb": awb,
                "mode": mode,
                "idempotency_key": idempotency_key,
            }
        )
        if self.before_write is not None:
            self.before_write()
        if self.mode == "definite_failure":
            raise TMSAuthenticationError(
                "TMS authentication failed",
                status_code=401,
            )

        payload = self.payment_response or {
            "payment_mode": "PREPAID_PENDING",
            "timeline": [
                {
                    "event_type": "PAYMENT_LINK_SENT",
                    "detail": "https://payments.example.test/pay/real-link",
                }
            ],
        }
        self.shipment_state = payload
        if self.mode == "payment_lost_response":
            raise TMSWriteUncertainError(
                "Write response was lost",
                status_code=500,
            )
        return {"verified": True, "state": payload}

    async def update_address(
        self,
        awb,
        *,
        line1,
        landmark,
        city,
        pincode,
        idempotency_key=None,
    ):
        self.address_calls.append(
            {
                "awb": awb,
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
                "idempotency_key": idempotency_key,
            }
        )
        self.shipment_state = {
            "address": {
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            }
        }
        return {"verified": True, "state": self.shipment_state}


def _create_conversation(
    session_factory,
    *,
    conversation_id="writeback-test",
    awb="AWB-WRITEBACK-1",
    state="collect_slot",
    human_takeover=False,
    state_data="{}",
    status="in_progress",
    resolved_at=None,
):
    with session_factory() as session:
        session.add(
            Shipment(
                awb=awb,
                current_status="ndr",
                language="english",
            )
        )
        session.add(
            Conversation(
                id=conversation_id,
                awb=awb,
                status=status,
                language="english",
                reason_code="CUSTOMER_UNREACHABLE",
                state=state,
                state_data=state_data,
                human_takeover=human_takeover,
                resolved_at=resolved_at,
            )
        )
        session.commit()
    return conversation_id


def _create_completed_prepaid_operation(
    session_factory,
    *,
    conversation_id="prepaid-reconcile-test",
    awb="AWB-PREPAID-RECOVER",
    terminal=True,
):
    status = "resolved" if terminal else "pending"
    state = "closed" if terminal else "writeback_pending"
    conversation_id = _create_conversation(
        session_factory,
        conversation_id=conversation_id,
        awb=awb,
        state=state,
        state_data='{"payment_mode":"prepaid"}',
        status=status,
        resolved_at=datetime.now(timezone.utc) if terminal else None,
    )
    with session_factory() as session:
        writeback = TMSWritebackService(session, FakeTMS(), conversation_id)
        operation_key, outcome_data = writeback.prepare(
            awb,
            "switch_prepaid",
            {"payment_mode": "prepaid"},
        )
        conversation = session.get(Conversation, conversation_id)
        shipment = session.get(Shipment, awb)
        shipment.current_status = "prepaid"
        if not terminal:
            conversation.state_data = json.dumps(
                {
                    "pending_writebacks": [
                        {
                            "operation_key": operation_key,
                            "outcome_type": "switch_prepaid",
                            "outcome_data": outcome_data,
                            "previous_state": "ndr",
                            "final_state": "closed",
                            "success_messages": [
                                "I will request a prepaid payment link."
                            ],
                            "language": "english",
                        }
                    ]
                },
                sort_keys=True,
            )
        session.add(
            IdempotencyRecord(
                operation_key=operation_key,
                scope="eval-tms-write",
                awb=awb,
                action_type="switch_prepaid",
                status="completed",
                request_payload=json.dumps(
                    {
                        "outcome_type": "switch_prepaid",
                        "outcome_data": outcome_data,
                        "previous_state": "ndr",
                    },
                    sort_keys=True,
                ),
                response_payload=json.dumps(
                    {
                        "verified": True,
                        "tms_result": {
                            "payment_mode": "PREPAID_PENDING",
                        },
                    },
                    sort_keys=True,
                ),
            )
        )
        session.add(
            ShipmentTimeline(
                awb=awb,
                event_type="tms_writeback",
                previous_state="ndr",
                new_state="prepaid",
                action_taken="switch_prepaid",
                conversation_id=conversation_id,
                writeback_result='{"verified":true}',
            )
        )
        session.add(
            StructuredOutcome(
                conversation_id=conversation_id,
                awb=awb,
                outcome_type="switch_prepaid",
                payment_mode="prepaid",
                confirmed=True,
            )
        )
        session.add(
            ConversationMessage(
                conversation_id=conversation_id,
                sender="agent",
                text="Prepaid payment will be recorded only if permitted.",
                masked_text="Prepaid payment will be recorded only if permitted.",
            )
        )
        session.commit()
    return conversation_id, operation_key


def _install_tms(monkeypatch, fake_tms):
    monkeypatch.setattr(
        conversation_service_module,
        "TMSClient",
        lambda api_key: fake_tms,
    )


def _count(session_factory, model, **filters):
    with session_factory() as session:
        statement = select(model)
        for field, value in filters.items():
            statement = statement.where(getattr(model, field) == value)
        return len(session.execute(statement).scalars().all())


@pytest.mark.asyncio
async def test_english_address_message_does_not_change_conversation_language(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_intent",
    )
    fake_tms = FakeTMS()
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="I want to correct my address",
            tms_api_key="test-key",
        )

    assert replies == ["Please send the complete corrected address."]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.language == "english"


@pytest.mark.asyncio
async def test_address_write_waits_for_explicit_customer_approval(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_landmark",
        state_data=json.dumps(
            {
                "line1": "42 Lake Road",
                "pincode": "560001",
                "city": "Mumbai",
            }
        ),
    )
    fake_tms = FakeTMS()
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        summary = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Near Lake Park",
            tms_api_key="test-key",
        )

    assert len(fake_tms.address_calls) == 0
    assert all(
        value in summary[0]
        for value in ("42 Lake Road", "560001", "Mumbai", "Near Lake Park")
    )
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == "confirm_address"
        assert conversation.status == "in_progress"
        assert _count(session_factory, IdempotencyRecord) == 0
        assert _count(session_factory, StructuredOutcome) == 0

    with session_factory() as session:
        reply = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="yes",
            tms_api_key="test-key",
        )

    assert reply == ["Thank you. I will submit this corrected address."]
    assert len(fake_tms.address_calls) == 1
    address_call = fake_tms.address_calls[0]
    assert {
        key: value
        for key, value in address_call.items()
        if key != "idempotency_key"
    } == {
        "awb": "AWB-WRITEBACK-1",
        "line1": "42 Lake Road",
        "landmark": "Near Lake Park",
        "city": "Mumbai",
        "pincode": "560001",
    }
    assert address_call["idempotency_key"]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        outcome = session.execute(select(StructuredOutcome)).scalar_one()
        assert conversation.status == "resolved"
        assert outcome.city == "Mumbai"
        assert outcome.pincode == "560001"


@pytest.mark.asyncio
async def test_serviceable_pincode_is_validated_and_city_is_requested(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_address_pincode",
        state_data=json.dumps(
            {
                "line1": "42 Lake Road",
                "pincode": "999999",
                "validated_pincode": "999999",
                "city": "Old City",
                "landmark": "Old Landmark",
            }
        ),
    )
    fake_tms = FakeTMS(
        pincode_response={
            "pincode": "400013",
            "valid": True,
            "serviceable": True,
        }
    )
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="400013",
            tms_api_key="test-key",
        )

    assert fake_tms.pincode_calls == ["400013"]
    assert replies == ["Please provide the city for this corrected address."]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        context = json.loads(conversation.state_data)
        assert conversation.state == "collect_city"
        assert context["pincode"] == "400013"
        assert context["validated_pincode"] == "400013"
        assert "city" not in context
        assert "landmark" not in context

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Mumbai",
            tms_api_key="test-key",
        )
    assert replies == ["Please send a nearby landmark."]
    assert fake_tms.pincode_calls == ["400013"]


@pytest.mark.parametrize(
    "response",
    [
        {"pincode": "000000", "valid": False, "serviceable": True},
        {"pincode": "000000", "valid": True, "serviceable": False},
    ],
)
@pytest.mark.asyncio
async def test_invalid_or_unserviceable_pincode_is_rejected(
    session_factory,
    monkeypatch,
    response,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_address_pincode",
        state_data=json.dumps({"line1": "42 Lake Road"}),
    )
    fake_tms = FakeTMS(pincode_response=response)
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="000000",
            tms_api_key="test-key",
        )

    assert fake_tms.pincode_calls == ["000000"]
    assert "invalid or not serviceable" in replies[0]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        context = json.loads(conversation.state_data)
        assert conversation.state == "collect_address_pincode"
        assert context == {"line1": "42 Lake Road"}
        assert _count(session_factory, IdempotencyRecord) == 0
        assert _count(session_factory, StructuredOutcome) == 0


@pytest.mark.parametrize(
    "response",
    [
        {"pincode": "400013", "valid": True},
        {"pincode": "999999", "valid": True, "serviceable": True},
        {"pincode": "400013", "valid": "true", "serviceable": "true"},
    ],
)
@pytest.mark.asyncio
async def test_unexpected_pincode_response_fails_closed(
    session_factory,
    monkeypatch,
    response,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_address_pincode",
        state_data=json.dumps({"line1": "42 Lake Road"}),
    )
    fake_tms = FakeTMS(pincode_response=response)
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="400013",
            tms_api_key="test-key",
        )

    assert fake_tms.pincode_calls == ["400013"]
    assert "couldn't verify" in replies[0]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == "collect_address_pincode"
        assert _count(session_factory, StructuredOutcome) == 0
        assert _count(session_factory, IdempotencyRecord) == 0


@pytest.mark.asyncio
async def test_pincode_tms_error_does_not_advance_address_flow(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_address_pincode",
        state_data=json.dumps({"line1": "42 Lake Road"}),
    )
    fake_tms = FakeTMS(
        pincode_error=TMSAuthenticationError(
            "TMS authentication failed",
            status_code=401,
        )
    )
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="400013",
            tms_api_key="test-key",
        )

    assert fake_tms.pincode_calls == ["400013"]
    assert "couldn't verify" in replies[0]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == "collect_address_pincode"
        assert _count(session_factory, StructuredOutcome) == 0
        assert _count(session_factory, IdempotencyRecord) == 0


@pytest.mark.asyncio
async def test_success_is_persisted_only_after_tms_verifies(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(session_factory)
    fake_tms = FakeTMS()

    def assert_pending_before_tms_write():
        with session_factory() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.status == "pending"
            assert conversation.state == "writeback_pending"
            assert _count(
                session_factory,
                ConversationMessage,
                sender="agent",
            ) == 0
            assert _count(session_factory, StructuredOutcome) == 0

    fake_tms.before_write = assert_pending_before_tms_write
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="evening",
            tms_api_key="test-key",
        )

    assert replies and "Confirmed" in replies[0]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        shipment = session.get(Shipment, "AWB-WRITEBACK-1")
        outcome = session.execute(select(StructuredOutcome)).scalar_one()
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        assert conversation.status == "resolved"
        assert conversation.state == "closed"
        assert shipment.current_status == "reattempt_scheduled"
        assert outcome.confirmed is True
        assert record.status == "completed"
        state_data = json.loads(conversation.state_data)
        assert state_data["slot"] == "evening"
        assert "pending_writebacks" not in state_data
        assert _count(session_factory, ShipmentTimeline) == 1
        assert _count(
            session_factory,
            ConversationMessage,
            sender="agent",
        ) == 1


@pytest.mark.asyncio
async def test_definite_tms_failure_keeps_operation_pending_without_success(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(session_factory)
    fake_tms = FakeTMS("definite_failure")
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="evening",
            tms_api_key="test-key",
        )

    assert replies and "not confirm" in replies[0].lower()
    assert "Confirmed." not in replies[0]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        context = json.loads(conversation.state_data)
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        assert conversation.status == "pending"
        assert conversation.state == "writeback_pending"
        assert context["pending_writebacks"][0]["outcome_type"] == (
            "reattempt_scheduled"
        )
        assert context["pending_writebacks"][0]["outcome_data"]["slot"] == "evening"
        assert record.status == "failed"
        assert _count(session_factory, StructuredOutcome) == 0
        assert _count(session_factory, ShipmentTimeline) == 0


@pytest.mark.asyncio
async def test_lost_response_reconciles_verified_write_without_repeating_it(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(session_factory)
    fake_tms = FakeTMS("lost_response")
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        first_reply = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="evening",
            tms_api_key="test-key",
        )
    assert first_reply and "not confirm" in first_reply[0].lower()

    with session_factory() as session:
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        operation_key = record.operation_key
        assert record.status == "uncertain"

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please check the request",
            tms_api_key="test-key",
        )

    assert replies and "Confirmed" in replies[0]
    assert fake_tms.write_keys == [operation_key]
    assert fake_tms.read_count == 1
    assert _count(session_factory, ShipmentTimeline) == 1
    assert _count(session_factory, StructuredOutcome) == 1


@pytest.mark.asyncio
async def test_uncertain_write_is_not_repeated_after_state_mismatch(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(session_factory)
    fake_tms = FakeTMS("retry_same_key")
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="evening",
            tms_api_key="test-key",
        )
    with session_factory() as session:
        await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please retry the pending request",
            tms_api_key="test-key",
        )

    assert len(fake_tms.write_keys) == 1
    assert fake_tms.read_count == 1
    assert _count(session_factory, ShipmentTimeline) == 0
    assert _count(session_factory, StructuredOutcome) == 0
    with session_factory() as session:
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        assert record.status == "uncertain"


@pytest.mark.asyncio
async def test_duplicate_processing_does_not_duplicate_write_or_timeline(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(session_factory)
    fake_tms = FakeTMS()
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="evening",
            tms_api_key="test-key",
        )
    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="evening",
            tms_api_key="test-key",
        )

    assert replies == ["This conversation is closed."]
    assert len(fake_tms.write_keys) == 1
    assert _count(session_factory, ShipmentTimeline) == 1
    assert _count(session_factory, StructuredOutcome) == 1


@pytest.mark.asyncio
async def test_unverified_write_result_is_not_persisted_as_completed(
    session_factory,
) -> None:
    conversation_id = _create_conversation(session_factory)

    class UnverifiedTMS:
        async def schedule_reattempt(self, *args, **kwargs):
            return {"status": "accepted"}

        async def get_shipment(self, awb):
            return {"awb": awb, "status": "ndr"}

    with session_factory() as session:
        service = TMSWritebackService(
            session,
            UnverifiedTMS(),
            conversation_id,
        )
        with pytest.raises(TMSWritebackFailure) as error:
            await service.execute(
                awb="AWB-WRITEBACK-1",
                previous_state="ndr",
                outcome_type="reattempt_scheduled",
                outcome_data={"date": "2026-12-23", "slot": "evening"},
            )

        assert error.value.uncertain is True
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        assert record.status == "uncertain"
        assert _count(session_factory, ShipmentTimeline) == 0
        assert _count(session_factory, StructuredOutcome) == 0


@pytest.mark.asyncio
async def test_prepaid_link_is_sent_without_resolving_or_claiming_payment(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_payment",
        awb="AWB-PREPAID-1",
    )
    fake_tms = FakeTMS()
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="yes",
            tms_api_key="test-key",
        )

    payment_url = "https://payments.example.test/pay/real-link"
    assert len(replies) == 1
    assert payment_url in replies[0]
    assert "not confirmed yet" in replies[0]
    assert fake_tms.payment_calls[0]["mode"] == "prepaid"
    with session_factory() as session:
        reminder = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="I have paid",
            tms_api_key="test-key",
        )
    assert payment_url in reminder[0]
    assert "not confirmed yet" in reminder[0]
    assert len(fake_tms.payment_calls) == 1
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        shipment = session.get(Shipment, "AWB-PREPAID-1")
        outcome = session.execute(select(StructuredOutcome)).scalar_one()
        assert conversation.status == "pending"
        assert conversation.state == "payment_pending"
        assert conversation.resolved_at is None
        assert shipment.current_status == "prepaid_pending"
        assert outcome.payment_mode == "prepaid"
        assert json.loads(conversation.state_data)["payment_url"] == payment_url
        assert _count(session_factory, ShipmentTimeline) == 1


@pytest.mark.asyncio
async def test_lost_prepaid_response_reconciles_real_link_without_second_write(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_payment",
        awb="AWB-PREPAID-UNCERTAIN",
    )
    fake_tms = FakeTMS("payment_lost_response")
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        first_reply = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="yes",
            tms_api_key="test-key",
        )
    assert "not confirm" in first_reply[0].lower()

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please check the payment link",
            tms_api_key="test-key",
        )

    assert "https://payments.example.test/pay/real-link" in replies[0]
    assert len(fake_tms.payment_calls) == 1
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        assert conversation.state == "payment_pending"
        assert conversation.status == "pending"
        assert conversation.resolved_at is None
        assert record.status == "completed"
        assert _count(session_factory, ShipmentTimeline) == 1
        assert _count(session_factory, StructuredOutcome) == 1


@pytest.mark.asyncio
async def test_missing_or_malformed_payment_url_stays_pending_and_deduplicated(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_payment",
        awb="AWB-PREPAID-NO-LINK",
    )
    fake_tms = FakeTMS(
        payment_response={
            "payment_mode": "PREPAID_PENDING",
            "timeline": [
                {
                    "event_type": "PAYMENT_LINK_SENT",
                    "detail": "payment URL unavailable",
                }
            ],
        }
    )
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        first_reply = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="yes",
            tms_api_key="test-key",
        )

    assert "not available yet" in first_reply[0]
    assert "http" not in first_reply[0]
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == "payment_link_pending"
        assert conversation.status == "pending"
        assert conversation.resolved_at is None
        assert _count(session_factory, StructuredOutcome) == 1

    with session_factory() as session:
        second_reply = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please check again",
            tms_api_key="test-key",
        )

    assert "not available yet" in second_reply[0]
    assert len(fake_tms.payment_calls) == 1
    assert _count(session_factory, ShipmentTimeline) == 1
    assert _count(session_factory, StructuredOutcome) == 1


@pytest.mark.asyncio
async def test_terminal_completed_prepaid_operation_recovers_link_by_get_only(
    session_factory,
    monkeypatch,
):
    conversation_id, operation_key = _create_completed_prepaid_operation(
        session_factory
    )
    payment_url = "https://payments.example.test/pay/recovered"
    fake_tms = FakeTMS()
    fake_tms.shipment_state = {
        "payment_mode": "PREPAID_PENDING",
        "timeline": [
            {
                "event_type": "PAYMENT_LINK_SENT",
                "detail": payment_url,
            }
        ],
    }
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please send the payment link",
            tms_api_key="test-key",
        )

    assert len(replies) == 1
    assert payment_url in replies[0]
    assert "not confirmed yet" in replies[0]
    assert fake_tms.read_count == 1
    assert fake_tms.write_keys == []
    with session_factory() as session:
        reminder = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Is the payment complete?",
            tms_api_key="test-key",
        )
    assert payment_url not in reminder[0]
    assert "not been confirmed yet" in reminder[0]
    assert fake_tms.read_count == 1
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        texts = session.execute(
            select(ConversationMessage.text).where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.sender == "agent",
            )
        ).scalars().all()
        assert conversation.status == "pending"
        assert conversation.state == "payment_pending"
        assert conversation.resolved_at is None
        assert json.loads(conversation.state_data)["payment_url"] == payment_url
        assert record.operation_key == operation_key
        assert record.status == "completed"
        assert sum(payment_url in text for text in texts) == 1
        assert _count(session_factory, ShipmentTimeline) == 1


@pytest.mark.asyncio
async def test_completed_pending_writeback_recovers_link_without_another_write(
    session_factory,
    monkeypatch,
):
    conversation_id, _ = _create_completed_prepaid_operation(
        session_factory,
        conversation_id="prepaid-reconcile-queued",
        awb="AWB-PREPAID-QUEUED",
        terminal=False,
    )
    payment_url = "https://payments.example.test/pay/queued"
    fake_tms = FakeTMS()
    fake_tms.shipment_state = {
        "payment_mode": "PREPAID_PENDING",
        "timeline": [
            {
                "event_type": "PAYMENT_LINK_SENT",
                "detail": payment_url,
            }
        ],
    }
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please check",
            tms_api_key="test-key",
        )

    assert len(replies) == 1
    assert payment_url in replies[0]
    assert fake_tms.read_count == 1
    assert fake_tms.write_keys == []
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == "payment_pending"
        assert conversation.status == "pending"
        assert conversation.resolved_at is None
        assert _count(session_factory, ShipmentTimeline) == 1


@pytest.mark.asyncio
async def test_terminal_unusable_link_restores_pending_without_sending_url(
    session_factory,
    monkeypatch,
):
    conversation_id, _ = _create_completed_prepaid_operation(
        session_factory,
        conversation_id="prepaid-reconcile-unusable",
        awb="AWB-PREPAID-UNUSABLE",
    )
    fake_tms = FakeTMS()
    fake_tms.shipment_state = {
        "payment_mode": "PREPAID_PENDING",
        "timeline": [
            {
                "event_type": "PAYMENT_LINK_SENT",
                "detail": "javascript:alert('not-a-payment-link')",
            }
        ],
    }
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please send the link",
            tms_api_key="test-key",
        )

    assert replies and "not available yet" in replies[0]
    assert "javascript:" not in replies[0]
    assert fake_tms.write_keys == []
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.status == "pending"
        assert conversation.state == "payment_link_pending"
        assert conversation.resolved_at is None
        assert "payment_url" not in json.loads(conversation.state_data)
        assert _count(session_factory, ConversationMessage, sender="agent") == 2
        assert _count(session_factory, ShipmentTimeline) == 1


@pytest.mark.asyncio
async def test_terminal_recovery_does_not_resend_link_already_in_history(
    session_factory,
    monkeypatch,
):
    conversation_id, _ = _create_completed_prepaid_operation(
        session_factory,
        conversation_id="prepaid-reconcile-already-sent",
        awb="AWB-PREPAID-ALREADY-SENT",
    )
    payment_url = "https://payments.example.test/pay/already-sent"
    with session_factory() as session:
        session.add(
            ConversationMessage(
                conversation_id=conversation_id,
                sender="agent",
                text=f"Payment link: {payment_url}",
                masked_text="Payment link: [REDACTED]",
            )
        )
        session.commit()

    fake_tms = FakeTMS()
    fake_tms.shipment_state = {
        "payment_mode": "PREPAID_PENDING",
        "timeline": [
            {
                "event_type": "PAYMENT_LINK_SENT",
                "detail": payment_url,
            }
        ],
    }
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Check the link",
            tms_api_key="test-key",
        )

    assert replies == []
    assert fake_tms.write_keys == []
    with session_factory() as session:
        texts = session.execute(
            select(ConversationMessage.text).where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.sender == "agent",
            )
        ).scalars().all()
        assert sum(payment_url in text for text in texts) == 1
        conversation = session.get(Conversation, conversation_id)
        assert conversation.status == "pending"
        assert conversation.state == "payment_pending"


@pytest.mark.asyncio
async def test_terminal_stop_does_not_trigger_prepaid_link_recovery(
    session_factory,
    monkeypatch,
):
    conversation_id, _ = _create_completed_prepaid_operation(
        session_factory,
        conversation_id="prepaid-reconcile-stop",
        awb="AWB-PREPAID-STOP",
    )
    fake_tms = FakeTMS()
    fake_tms.shipment_state = {
        "payment_mode": "PREPAID_PENDING",
        "timeline": [
            {
                "event_type": "PAYMENT_LINK_SENT",
                "detail": "https://payments.example.test/pay/stop",
            }
        ],
    }
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="STOP",
            tms_api_key="test-key",
        )

    assert replies == ["This conversation is closed."]
    assert fake_tms.read_count == 0
    assert fake_tms.write_keys == []


@pytest.mark.asyncio
async def test_concurrent_terminal_recovery_sends_link_once(
    session_factory,
    monkeypatch,
):
    conversation_id, _ = _create_completed_prepaid_operation(
        session_factory,
        conversation_id="prepaid-reconcile-concurrent",
        awb="AWB-PREPAID-CONCURRENT",
    )
    payment_url = "https://payments.example.test/pay/concurrent"
    fake_tms = FakeTMS()
    fake_tms.shipment_state = {
        "payment_mode": "PREPAID_PENDING",
        "timeline": [
            {
                "event_type": "PAYMENT_LINK_SENT",
                "detail": payment_url,
            }
        ],
    }
    barrier = asyncio.Barrier(2)

    async def wait_for_both_gets():
        await barrier.wait()

    fake_tms.get_shipment_hook = wait_for_both_gets
    _install_tms(monkeypatch, fake_tms)

    async def request_link():
        with session_factory() as session:
            return await ConversationService(session).continue_conversation(
                conversation_id=conversation_id,
                text="Please send the link",
                tms_api_key="test-key",
            )

    results = await asyncio.gather(request_link(), request_link())

    assert sum(
        payment_url in reply
        for replies in results
        for reply in replies
    ) == 1
    assert fake_tms.read_count == 2
    assert fake_tms.write_keys == []
    with session_factory() as session:
        messages = session.execute(
            select(ConversationMessage.text).where(
                ConversationMessage.conversation_id == conversation_id,
                ConversationMessage.sender == "agent",
            )
        ).scalars().all()
        assert sum(payment_url in text for text in messages) == 1
        conversation = session.get(Conversation, conversation_id)
        assert conversation.status == "pending"
        assert conversation.state == "payment_pending"
        assert _count(session_factory, ShipmentTimeline) == 1


@pytest.mark.asyncio
async def test_stop_blocks_replies_locally_before_tms_opt_out(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        state="collect_intent",
        awb="AWB-STOP-1",
    )
    fake_tms = FakeTMS()

    def assert_local_opt_out_precedes_tms():
        with session_factory() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.status == "pending"
            assert session.get(CustomerOptOut, "AWB-STOP-1") is not None
            assert _count(
                session_factory,
                ConversationMessage,
                sender="agent",
            ) == 0

    fake_tms.before_write = assert_local_opt_out_precedes_tms
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="STOP",
            tms_api_key="test-key",
        )

    assert replies and "stop all automated messages" in replies[0].lower()
    assert fake_tms.opt_out_calls == 1
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.status == "opted_out"
        assert session.get(CustomerOptOut, "AWB-STOP-1") is not None
    with session_factory() as session:
        await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please deliver it",
            tms_api_key="test-key",
        )
    assert fake_tms.opt_out_calls == 1


@pytest.mark.asyncio
async def test_human_takeover_does_not_trigger_automated_writeback(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(
        session_factory,
        human_takeover=True,
    )
    fake_tms = FakeTMS()
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="evening",
            tms_api_key="test-key",
        )

    assert replies == ["This conversation is with a human operator."]
    assert fake_tms.write_keys == []
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.status == "in_progress"
        assert conversation.state == "collect_slot"
        assert _count(session_factory, StructuredOutcome) == 0


@pytest.mark.asyncio
async def test_local_commit_failure_reconciles_without_claiming_success(
    session_factory,
    monkeypatch,
):
    conversation_id = _create_conversation(session_factory)
    fake_tms = FakeTMS()
    _install_tms(monkeypatch, fake_tms)

    with session_factory() as session:
        original_commit = session.commit
        commit_count = 0

        def fail_final_commit():
            nonlocal commit_count
            commit_count += 1
            if commit_count == 3:
                raise SQLAlchemyError("Simulated local commit failure")
            original_commit()

        monkeypatch.setattr(session, "commit", fail_final_commit)
        with pytest.raises(SQLAlchemyError):
            await ConversationService(session).continue_conversation(
                conversation_id=conversation_id,
                text="evening",
                tms_api_key="test-key",
            )

    assert len(fake_tms.write_keys) == 1
    with session_factory() as session:
        conversation = session.get(Conversation, conversation_id)
        record = session.execute(select(IdempotencyRecord)).scalar_one()
        assert conversation.status == "pending"
        assert record.status == "pending"
        assert _count(session_factory, ConversationMessage, sender="agent") == 0
        assert _count(session_factory, StructuredOutcome) == 0
        assert _count(session_factory, ShipmentTimeline) == 0

    with session_factory() as session:
        replies = await ConversationService(session).continue_conversation(
            conversation_id=conversation_id,
            text="Please verify",
            tms_api_key="test-key",
        )

    assert replies and "Confirmed" in replies[0]
    assert len(fake_tms.write_keys) == 1
    assert fake_tms.read_count == 1
    assert _count(session_factory, StructuredOutcome) == 1
    assert _count(session_factory, ShipmentTimeline) == 1
