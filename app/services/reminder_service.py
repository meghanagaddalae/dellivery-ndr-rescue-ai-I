"""Safe one-reminder reminder policy."""

from datetime import datetime, timedelta, timezone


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
