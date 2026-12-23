"""Single-leader lifecycle scheduler for internal conversation reminders."""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.reminder import ReminderSchedulerLease


LOGGER = logging.getLogger(__name__)
LEASE_NAME = "internal-reminders"


class ReminderDispatcher(Protocol):
    def dispatch_due_reminders(self) -> int: ...


class ReminderScheduler:
    """Run bounded reminder sweeps under a database-coordinated lease."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        dispatcher: ReminderDispatcher,
        *,
        poll_interval_seconds: float,
    ) -> None:
        self.session_factory = session_factory
        self.dispatcher = dispatcher
        self.poll_interval_seconds = poll_interval_seconds
        self.owner_id = str(uuid.uuid4())
        self.lease_duration_seconds = max(60.0, poll_interval_seconds * 3)
        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(
            self._run(),
            name="internal-reminder-scheduler",
        )

    async def stop(self) -> None:
        if self._task is None:
            return
        if self._stop_event is not None:
            self._stop_event.set()
        try:
            await self._task
        finally:
            self._task = None
            self._stop_event = None

    async def _run(self) -> None:
        try:
            while self._stop_event is not None and not self._stop_event.is_set():
                try:
                    is_leader = await asyncio.to_thread(self._acquire_or_renew_lease)
                    if is_leader:
                        await asyncio.to_thread(
                            self.dispatcher.dispatch_due_reminders
                        )
                except SQLAlchemyError:
                    LOGGER.exception("Internal reminder scheduler database operation failed")

                if self._stop_event is None or self._stop_event.is_set():
                    break
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self.poll_interval_seconds,
                    )
                except asyncio.TimeoutError:
                    pass
        finally:
            await asyncio.to_thread(self._release_lease)

    def _acquire_or_renew_lease(self) -> bool:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=self.lease_duration_seconds)
        with self.session_factory() as session:
            if session.get(ReminderSchedulerLease, LEASE_NAME) is None:
                session.add(
                    ReminderSchedulerLease(
                        name=LEASE_NAME,
                        owner_id=None,
                        expires_at=None,
                    )
                )
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()

            acquired = session.execute(
                update(ReminderSchedulerLease)
                .where(
                    ReminderSchedulerLease.name == LEASE_NAME,
                    or_(
                        ReminderSchedulerLease.owner_id == self.owner_id,
                        ReminderSchedulerLease.expires_at.is_(None),
                        ReminderSchedulerLease.expires_at <= now,
                    ),
                )
                .values(
                    owner_id=self.owner_id,
                    expires_at=expires_at,
                )
            )
            session.commit()
            return acquired.rowcount == 1

    def _release_lease(self) -> None:
        with self.session_factory() as session:
            session.execute(
                update(ReminderSchedulerLease)
                .where(
                    ReminderSchedulerLease.name == LEASE_NAME,
                    ReminderSchedulerLease.owner_id == self.owner_id,
                )
                .values(owner_id=None, expires_at=None)
            )
            session.commit()
