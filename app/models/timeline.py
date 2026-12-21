"""Shipment timeline and idempotency persistence."""

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class ShipmentTimeline(Base):
    __tablename__ = "shipment_timelines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    awb: Mapped[str] = mapped_column(
        ForeignKey("shipments.awb", ondelete="CASCADE"),
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )
    previous_state: Mapped[Optional[str]] = mapped_column(String(100))
    new_state: Mapped[Optional[str]] = mapped_column(String(100))
    action_taken: Mapped[Optional[str]] = mapped_column(Text)
    conversation_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"),
        index=True,
    )
    writeback_result: Mapped[Optional[str]] = mapped_column(Text)

    shipment: Mapped["Shipment"] = relationship(back_populates="timelines")


Index("ix_shipment_timelines_awb_timestamp", ShipmentTimeline.awb, ShipmentTimeline.timestamp)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "operation_key",
            "scope",
            name="uq_idempotency_operation_scope",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operation_key: Mapped[str] = mapped_column(String(255), index=True)
    scope: Mapped[str] = mapped_column(String(255), index=True)
    awb: Mapped[str] = mapped_column(String(100), index=True)
    action_type: Mapped[str] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(50), index=True)
    request_payload: Mapped[Optional[str]] = mapped_column(Text)
    response_payload: Mapped[Optional[str]] = mapped_column(Text)
    error_payload: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
