"""Persistence for the single active reminder scheduler lease."""

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ReminderSchedulerLease(Base):
    __tablename__ = "reminder_scheduler_leases"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    owner_id: Mapped[Optional[str]] = mapped_column(String(36))
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
