"""Operations metrics."""

from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.conversation import Conversation
from app.models.shipment import Shipment


router = APIRouter(prefix="/api/operations", tags=["operations"])


@router.get("/metrics")
def get_metrics(db: Session = Depends(get_db)) -> dict:
    shipments = db.execute(select(Shipment)).scalars().all()
    conversations = db.execute(select(Conversation)).scalars().all()

    contacted = sum(
        1 for conversation in conversations
        if conversation.started_at is not None
    )
    resolved = sum(
        1 for conversation in conversations
        if conversation.status in {"resolved", "closed", "opted_out"}
    )
    rescued = sum(
        1 for shipment in shipments
        if shipment.current_status in {
            "reattempt_scheduled",
            "address_updated",
            "prepaid",
        }
    )
    pending = sum(
        1 for conversation in conversations
        if conversation.status in {"in_progress", "pending"}
    )

    resolution_times = []
    for conversation in conversations:
        if conversation.resolved_at is not None:
            resolution_times.append(
                (conversation.resolved_at - conversation.started_at).total_seconds()
            )
    average_seconds = (
        sum(resolution_times) / len(resolution_times)
        if resolution_times
        else 0
    )

    total = len(shipments)
    rescue_percentage = (rescued / total * 100) if total else 0

    return {
        "total_ndr_shipments": total,
        "contacted_customers": contacted,
        "resolved_conversations": resolved,
        "rescued_shipments": rescued,
        "rescue_percentage": round(rescue_percentage, 2),
        "pending_conversations": pending,
        "average_resolution_seconds": round(average_seconds, 2),
    }
