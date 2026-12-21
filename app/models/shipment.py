"""Shipment persistence models."""

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Shipment(Base):
    __tablename__ = "shipments"

    awb: Mapped[str] = mapped_column(String(100), primary_key=True)
    brand_id: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    customer_name: Mapped[Optional[str]] = mapped_column(String(200))
    customer_phone_masked: Mapped[Optional[str]] = mapped_column(String(50))
    current_status: Mapped[str] = mapped_column(String(50), index=True)
    ndr_reason: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    language: Mapped[str] = mapped_column(String(20), default="english", index=True)
    raw_tms_payload: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    ndr_events: Mapped[list["NDREvent"]] = relationship(
        back_populates="shipment",
        cascade="all, delete-orphan",
    )
    conversations: Mapped[list["Conversation"]] = relationship(
        back_populates="shipment",
        cascade="all, delete-orphan",
    )
    timelines: Mapped[list["ShipmentTimeline"]] = relationship(
        back_populates="shipment",
        cascade="all, delete-orphan",
    )


class NDREvent(Base):
    __tablename__ = "ndr_events"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    awb: Mapped[str] = mapped_column(
        ForeignKey("shipments.awb", ondelete="CASCADE"),
        index=True,
    )
    reason_code: Mapped[str] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(50), index=True)
    ndr_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    raw_tms_payload: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    shipment: Mapped["Shipment"] = relationship(back_populates="ndr_events")


Index("ix_ndr_events_awb_status", NDREvent.awb, NDREvent.status)
