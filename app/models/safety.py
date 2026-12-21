"""Customer opt-out and human takeover persistence."""

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class CustomerOptOut(Base):
    __tablename__ = "customer_optouts"

    awb: Mapped[str] = mapped_column(
        String(100),
        ForeignKey("shipments.awb", ondelete="CASCADE"),
        primary_key=True,
    )
    opt_out_keyword: Mapped[Optional[str]] = mapped_column(String(50))
    reason: Mapped[Optional[str]] = mapped_column(Text)
    automated_messages_disabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class HumanTakeover(Base):
    __tablename__ = "human_takeovers"
    __table_args__ = (
        UniqueConstraint("conversation_id", name="uq_human_takeover_conversation"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        index=True,
    )
    awb: Mapped[str] = mapped_column(
        String(100),
        ForeignKey("shipments.awb", ondelete="CASCADE"),
        index=True,
    )
    agent_name: Mapped[str] = mapped_column(String(100))
    reason: Mapped[Optional[str]] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    taken_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    returned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
