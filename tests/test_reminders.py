"""Reminder dispatch eligibility, concurrency, persistence, and lifecycle tests."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.conversation import Conversation, ConversationMessage
from app.models.reminder import ReminderSchedulerLease
from app.models.safety import CustomerOptOut, HumanTakeover
from app.models.shipment import Shipment
from app.services.reminder_scheduler import LEASE_NAME, ReminderScheduler
from app.services.reminder_service import InternalReminderDispatcher


def _session_factory(tmp_path):
    import app.models  # noqa: F401

    engine = create_engine(
        f"sqlite:///{tmp_path / 'reminders.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    return engine, factory


def _add_conversation(
    session,
    conversation_id: str,
    *,
    now: datetime,
    status: str = "in_progress",
    state: str = "collect_intent",
    language: str = "english",
    reminder_sent: bool = False,
    human_takeover: bool = False,
    last_customer_message_at: datetime | None = None,
) -> Conversation:
    awb = f"REMINDER-{conversation_id}"
    session.add(
        Shipment(
            awb=awb,
            current_status="ndr",
            language=language,
        )
    )
    conversation = Conversation(
        id=conversation_id,
        awb=awb,
        status=status,
        language=language,
        reason_code="CUSTOMER_UNREACHABLE",
        state=state,
        reminder_sent=reminder_sent,
        human_takeover=human_takeover,
        last_customer_message_at=last_customer_message_at
        if last_customer_message_at is not None
        else now - timedelta(hours=2),
    )
    session.add(conversation)
    session.flush()
    return conversation


def test_due_reminder_is_persisted_once_internally(tmp_path) -> None:
    engine, factory = _session_factory(tmp_path)
    now = datetime.now(timezone.utc)
    with factory() as session:
        _add_conversation(session, "eligible", now=now, language="tamil")
        session.commit()

    dispatcher = InternalReminderDispatcher(factory, delay_seconds=3600)
    assert dispatcher.dispatch_due_reminders(now=now) == 1
    assert dispatcher.dispatch_due_reminders(now=now) == 0

    with factory() as session:
        conversation = session.get(Conversation, "eligible")
        message = session.execute(
            select(ConversationMessage).where(
                ConversationMessage.conversation_id == "eligible"
            )
        ).scalar_one()
        assert conversation is not None
        assert conversation.reminder_sent is True
        assert message.sender == "agent"
        assert "நினைவூட்டல்" in message.text

    engine.dispose()


def test_ineligible_conversations_never_receive_reminders(tmp_path) -> None:
    engine, factory = _session_factory(tmp_path)
    now = datetime.now(timezone.utc)
    with factory() as session:
        _add_conversation(session, "terminal", now=now, status="closed")
        _add_conversation(session, "wrong-state", now=now, state="writeback_pending")
        _add_conversation(session, "taken-flag", now=now, human_takeover=True)
        _add_conversation(session, "already-reminded", now=now, reminder_sent=True)
        _add_conversation(
            session,
            "recent",
            now=now,
            last_customer_message_at=now - timedelta(minutes=5),
        )
        missing_timestamp = _add_conversation(session, "no-timestamp", now=now)
        missing_timestamp.last_customer_message_at = None
        _add_conversation(session, "opted-out", now=now)
        _add_conversation(session, "active-takeover", now=now)
        _add_conversation(
            session,
            "resolved",
            now=now,
            status="resolved",
        )
        session.add(
            CustomerOptOut(
                awb="REMINDER-opted-out",
                opt_out_keyword="STOP",
                automated_messages_disabled=True,
            )
        )
        session.add(
            HumanTakeover(
                conversation_id="active-takeover",
                awb="REMINDER-active-takeover",
                agent_name="Test agent",
                active=True,
            )
        )
        session.commit()

    dispatcher = InternalReminderDispatcher(factory, delay_seconds=3600)
    assert dispatcher.dispatch_due_reminders(now=now) == 0
    with factory() as session:
        reminder_count = session.scalar(
            select(func.count(ConversationMessage.id))
        )
        assert reminder_count == 0

    engine.dispose()


def test_zero_delay_disables_reminder_dispatch(tmp_path) -> None:
    engine, factory = _session_factory(tmp_path)
    now = datetime.now(timezone.utc)
    with factory() as session:
        _add_conversation(session, "disabled", now=now)
        session.commit()

    dispatcher = InternalReminderDispatcher(factory, delay_seconds=0)
    assert dispatcher.dispatch_due_reminders(now=now) == 0

    with factory() as session:
        conversation = session.get(Conversation, "disabled")
        assert conversation is not None
        assert conversation.reminder_sent is False
        assert session.scalar(select(func.count(ConversationMessage.id))) == 0

    engine.dispose()


def test_concurrent_dispatchers_claim_only_one_reminder(tmp_path) -> None:
    engine, factory = _session_factory(tmp_path)
    now = datetime.now(timezone.utc)
    with factory() as session:
        _add_conversation(session, "concurrent", now=now)
        session.commit()

    dispatcher1 = InternalReminderDispatcher(factory, delay_seconds=3600)
    dispatcher2 = InternalReminderDispatcher(factory, delay_seconds=3600)
    start = Barrier(2)

    def run(dispatcher: InternalReminderDispatcher) -> int:
        start.wait(timeout=5)
        return dispatcher.dispatch_due_reminders(now=now)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run, (dispatcher1, dispatcher2)))

    assert sum(results) == 1
    with factory() as session:
        assert session.scalar(
            select(func.count(ConversationMessage.id)).where(
                ConversationMessage.conversation_id == "concurrent"
            )
        ) == 1
        assert session.get(Conversation, "concurrent").reminder_sent is True

    engine.dispose()


def test_scheduler_start_stop_and_database_leader_election(tmp_path) -> None:
    engine, factory = _session_factory(tmp_path)

    class CountingDispatcher:
        def __init__(self) -> None:
            self.calls = 0

        def dispatch_due_reminders(self) -> int:
            self.calls += 1
            return 0

    async def exercise_scheduler() -> None:
        dispatcher1 = CountingDispatcher()
        dispatcher2 = CountingDispatcher()
        scheduler1 = ReminderScheduler(
            factory,
            dispatcher1,
            poll_interval_seconds=0.01,
        )
        scheduler2 = ReminderScheduler(
            factory,
            dispatcher2,
            poll_interval_seconds=0.01,
        )

        await scheduler1.start()
        task = scheduler1._task
        await scheduler1.start()
        assert scheduler1._task is task
        await scheduler2.start()
        await asyncio.sleep(0.06)

        assert scheduler1.is_running
        assert scheduler2.is_running
        assert (dispatcher1.calls > 0) != (dispatcher2.calls > 0)

        await scheduler1.stop()
        await scheduler2.stop()
        assert not scheduler1.is_running
        assert not scheduler2.is_running

    asyncio.run(exercise_scheduler())

    with factory() as session:
        lease = session.get(ReminderSchedulerLease, LEASE_NAME)
        assert lease is not None
        assert lease.owner_id is None
        assert lease.expires_at is None

    engine.dispose()
