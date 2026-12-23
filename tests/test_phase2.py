"""Phase 2 database model tests."""

from sqlalchemy import inspect, select

from app.database import SessionLocal, engine, init_db
from app.models import (
    Conversation,
    ConversationMessage,
    CustomerOptOut,
    HumanTakeover,
    IdempotencyRecord,
    NDREvent,
    Shipment,
    ShipmentTimeline,
    StructuredOutcome,
)


EXPECTED_TABLES = {
    "shipments",
    "ndr_events",
    "conversations",
    "conversation_messages",
    "structured_outcomes",
    "shipment_timelines",
    "idempotency_records",
    "customer_optouts",
    "human_takeovers",
    "reminder_scheduler_leases",
}


def test_database_initialization_creates_expected_tables() -> None:
    init_db()

    table_names = set(inspect(engine).get_table_names())

    assert EXPECTED_TABLES.issubset(table_names)


def test_shipment_conversation_relationship_and_writeback_records() -> None:
    init_db()

    with SessionLocal() as session:
        stale_shipment = session.get(Shipment, "TEST-AWB-PHASE2")
        if stale_shipment is not None:
            session.delete(stale_shipment)
            session.commit()

        stale_idempotency = session.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.operation_key == "phase2-reattempt",
                IdempotencyRecord.scope == "tms-write",
            )
        ).scalar_one_or_none()
        if stale_idempotency is not None:
            session.delete(stale_idempotency)
            session.commit()

        shipment = Shipment(
            awb="TEST-AWB-PHASE2",
            current_status="ndr",
            ndr_reason="CUSTOMER_UNREACHABLE",
            language="english",
        )
        session.add(shipment)

        conversation = Conversation(
            id="phase2-conversation",
            awb=shipment.awb,
            status="in_progress",
            language="english",
            reason_code="CUSTOMER_UNREACHABLE",
            state="started",
        )
        session.add(conversation)
        session.flush()

        session.add(
            ConversationMessage(
                conversation_id=conversation.id,
                sender="agent",
                text="How can we help?",
                masked_text="How can we help?",
            )
        )
        session.add(
            StructuredOutcome(
                conversation_id=conversation.id,
                awb=shipment.awb,
                outcome_type="reattempt_scheduled",
                confirmed=True,
            )
        )
        session.add(
            ShipmentTimeline(
                awb=shipment.awb,
                event_type="conversation_outcome",
                previous_state="ndr",
                new_state="reattempt_scheduled",
                action_taken="Schedule re-attempt",
                conversation_id=conversation.id,
                writeback_result="verified",
            )
        )
        session.add(
            IdempotencyRecord(
                operation_key="phase2-reattempt",
                scope="tms-write",
                awb=shipment.awb,
                action_type="reattempt",
                status="completed",
            )
        )
        session.commit()

        loaded = session.get(Shipment, "TEST-AWB-PHASE2")
        assert loaded is not None
        assert loaded.conversations[0].messages[0].text == "How can we help?"
        assert loaded.conversations[0].outcomes[0].confirmed is True
        assert loaded.timelines[0].conversation_id == "phase2-conversation"

        session.delete(loaded)
        stale_idempotency = session.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.operation_key == "phase2-reattempt",
                IdempotencyRecord.scope == "tms-write",
            )
        ).scalar_one_or_none()
        if stale_idempotency is not None:
            session.delete(stale_idempotency)
        session.commit()
