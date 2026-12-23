"""Safe one-reminder reminder policy."""

from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.agent.safety import mask_pii
from app.models.conversation import Conversation, ConversationMessage
from app.models.safety import CustomerOptOut, HumanTakeover


AWAITING_CUSTOMER_STATES = frozenset({
    "collect_intent",
    "collect_slot",
    "collect_address",
    "collect_address_pincode",
    "collect_city",
    "collect_landmark",
    "confirm_address",
    "collect_rto_confirmation",
    "collect_payment",
})

REMINDER_TEXTS = {
    "english": "Reminder: Please reply when you are ready to continue with delivery recovery.",
    "hindi": "Reminder: Delivery recovery jaari rakhne ke liye jab taiyar hon, jawab dein.",
    "hinglish": "Reminder: Delivery recovery continue karne ke liye jab ready hon, reply karein.",
    "tamil": "நினைவூட்டல்: டெலிவரி தொடர்பான உதவியைத் தொடர தயாரானதும் பதிலளிக்கவும்.",
}


class ReminderPolicy:
    """Decide whether exactly one reminder is eligible to be sent."""

    def __init__(self, delay_seconds: int) -> None:
        self.delay_seconds = max(0, delay_seconds)

    def should_remind(
        self,
        *,
        reminder_sent: bool,
        human_takeover: bool,
        opt_out: bool,
        closed: bool,
        last_customer_message_at: datetime | None,
        now: datetime | None = None,
    ) -> bool:
        if reminder_sent or human_takeover or opt_out or closed:
            return False
        if last_customer_message_at is None:
            return False

        now = now or datetime.now(timezone.utc)
        if last_customer_message_at.tzinfo is None:
            last_customer_message_at = last_customer_message_at.replace(
                tzinfo=timezone.utc
            )

        return now >= last_customer_message_at + timedelta(
            seconds=self.delay_seconds
        )


class InternalReminderDispatcher:
    """Persist one internal reminder message without external delivery."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        delay_seconds: int,
        batch_size: int = 50,
    ) -> None:
        self.session_factory = session_factory
        self.policy = ReminderPolicy(delay_seconds)
        self.batch_size = batch_size

    def dispatch_due_reminders(
        self,
        *,
        now: datetime | None = None,
    ) -> int:
        if self.policy.delay_seconds == 0:
            return 0
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=timezone.utc)
        cutoff = current_time - timedelta(seconds=self.policy.delay_seconds)
        predicates = self._eligibility_predicates(cutoff)

        with self.session_factory() as session:
            candidates = session.execute(
                select(Conversation)
                .where(*predicates)
                .order_by(Conversation.last_customer_message_at.asc())
                .limit(self.batch_size)
            ).scalars().all()

        dispatched = 0
        for candidate in candidates:
            if not self.policy.should_remind(
                reminder_sent=candidate.reminder_sent,
                human_takeover=candidate.human_takeover,
                opt_out=False,
                closed=(
                    candidate.status != "in_progress"
                    or candidate.resolved_at is not None
                    or candidate.state not in AWAITING_CUSTOMER_STATES
                ),
                last_customer_message_at=candidate.last_customer_message_at,
                now=current_time,
            ):
                continue

            with self.session_factory() as session:
                claim = session.execute(
                    update(Conversation)
                    .where(
                        Conversation.id == candidate.id,
                        *self._eligibility_predicates(cutoff),
                    )
                    .values(reminder_sent=True)
                )
                if claim.rowcount != 1:
                    session.rollback()
                    continue

                language = session.execute(
                    select(Conversation.language).where(
                        Conversation.id == candidate.id
                    )
                ).scalar_one()
                text = REMINDER_TEXTS.get(language, REMINDER_TEXTS["english"])
                session.add(
                    ConversationMessage(
                        conversation_id=candidate.id,
                        sender="agent",
                        text=text,
                        masked_text=mask_pii(text),
                    )
                )
                session.commit()
                dispatched += 1

        return dispatched

    @staticmethod
    def _eligibility_predicates(
        cutoff: datetime,
    ) -> list[ColumnElement[bool]]:
        opted_out = (
            select(CustomerOptOut.awb)
            .where(CustomerOptOut.awb == Conversation.awb)
            .exists()
        )
        active_takeover = (
            select(HumanTakeover.id)
            .where(
                HumanTakeover.conversation_id == Conversation.id,
                HumanTakeover.active.is_(True),
            )
            .exists()
        )
        return [
            Conversation.status == "in_progress",
            Conversation.resolved_at.is_(None),
            Conversation.state.in_(AWAITING_CUSTOMER_STATES),
            Conversation.human_takeover.is_(False),
            Conversation.reminder_sent.is_(False),
            Conversation.last_customer_message_at.is_not(None),
            Conversation.last_customer_message_at <= cutoff,
            ~opted_out,
            ~active_takeover,
        ]
