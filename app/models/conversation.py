"""Conversation and message persistence models."""

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_awb_status", "awb", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    awb: Mapped[str] = mapped_column(
        ForeignKey("shipments.awb", ondelete="CASCADE"),
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(50),
        default="in_progress",
        index=True,
    )
    language: Mapped[str] = mapped_column(String(20), default="english")
    reason_code: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    state: Mapped[str] = mapped_column(String(100), default="started")
    state_data: Mapped[Optional[str]] = mapped_column(Text)
    tms_api_key_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    reminder_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    human_takeover: Mapped[bool] = mapped_column(Boolean, default=False)
    human_takeover_by: Mapped[Optional[str]] = mapped_column(String(100))
    human_takeover_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True)
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_customer_message_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True)
    )

    shipment: Mapped["Shipment"] = relationship(back_populates="conversations")
    messages: Mapped[list["ConversationMessage"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
    )
    outcomes: Mapped[list["StructuredOutcome"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
    )


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        index=True,
    )
    sender: Mapped[str] = mapped_column(String(20), index=True)
    text: Mapped[str] = mapped_column(Text)
    masked_text: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")
