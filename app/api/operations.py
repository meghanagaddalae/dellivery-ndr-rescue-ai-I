"""Internal operations APIs for the Streamlit console."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import require_operations_api_key
from app.database import get_db
from app.models.conversation import Conversation, ConversationMessage
from app.models.safety import HumanTakeover
from app.models.shipment import Shipment
from app.models.timeline import ShipmentTimeline


router = APIRouter(
    prefix="/api/operations",
    tags=["operations"],
    dependencies=[Depends(require_operations_api_key)],
)


@router.get("/shipments")
def list_shipments(
    awb: str | None = Query(default=None),
    reason: str | None = Query(default=None),
    shipment_status: str | None = Query(default=None),
    language: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[dict]:
    statement = select(Shipment)
    if awb:
        statement = statement.where(Shipment.awb.ilike(f"%{awb}%"))
    if reason:
        statement = statement.where(Shipment.ndr_reason == reason)
    if shipment_status:
        statement = statement.where(Shipment.current_status == shipment_status)
    if language:
        statement = statement.where(Shipment.language == language)

    shipments = db.execute(statement.order_by(Shipment.updated_at.desc())).scalars().all()
    return [
        {
            "awb": shipment.awb,
            "status": shipment.current_status,
            "ndr_reason": shipment.ndr_reason,
            "language": shipment.language,
            "updated_at": shipment.updated_at.isoformat() if shipment.updated_at else None,
        }
        for shipment in shipments
    ]


@router.get("/shipments/{awb}/conversation")
def get_conversation(
    awb: str,
    db: Session = Depends(get_db),
) -> dict:
    conversation = db.execute(
        select(Conversation)
        .where(Conversation.awb == awb)
        .order_by(Conversation.started_at.desc())
    ).scalars().first()
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    messages = db.execute(
        select(ConversationMessage)
        .where(ConversationMessage.conversation_id == conversation.id)
        .order_by(ConversationMessage.created_at.asc())
    ).scalars().all()

    return {
        "conversation_id": conversation.id,
        "status": conversation.status,
        "language": conversation.language,
        "state": conversation.state,
        "human_takeover": conversation.human_takeover,
        "messages": [
            {
                "sender": message.sender,
                "text": message.text,
                "created_at": message.created_at.isoformat(),
            }
            for message in messages
        ],
    }


@router.get("/shipments/{awb}/timeline")
def get_timeline(
    awb: str,
    db: Session = Depends(get_db),
) -> list[dict]:
    records = db.execute(
        select(ShipmentTimeline)
        .where(ShipmentTimeline.awb == awb)
        .order_by(ShipmentTimeline.timestamp.asc())
    ).scalars().all()
    return [
        {
            "event_type": record.event_type,
            "timestamp": record.timestamp.isoformat(),
            "previous_state": record.previous_state,
            "new_state": record.new_state,
            "action_taken": record.action_taken,
            "conversation_id": record.conversation_id,
            "writeback_result": record.writeback_result,
        }
        for record in records
    ]


@router.post("/conversations/{conversation_id}/takeover")
def take_over(
    conversation_id: str,
    agent_name: str = Query(min_length=1),
    reason: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conversation.human_takeover = True
    conversation.human_takeover_by = agent_name
    conversation.human_takeover_at = datetime.utcnow()

    existing = db.execute(
        select(HumanTakeover).where(
            HumanTakeover.conversation_id == conversation_id,
        )
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            HumanTakeover(
                conversation_id=conversation_id,
                awb=conversation.awb,
                agent_name=agent_name,
                reason=reason,
                active=True,
            )
        )
    else:
        existing.agent_name = agent_name
        existing.reason = reason
        existing.active = True
        existing.taken_at = datetime.utcnow()
        existing.returned_at = None

    db.commit()
    return {"conversation_id": conversation_id, "human_takeover": True}


@router.post("/conversations/{conversation_id}/resume")
def resume(
    conversation_id: str,
    db: Session = Depends(get_db),
) -> dict:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conversation.human_takeover = False
    conversation.human_takeover_by = None
    active_takeovers = db.execute(
        select(HumanTakeover).where(
            HumanTakeover.conversation_id == conversation_id,
            HumanTakeover.active.is_(True),
        )
    ).scalars().all()
    for takeover in active_takeovers:
        takeover.active = False
        takeover.returned_at = datetime.utcnow()

    db.commit()
    return {"conversation_id": conversation_id, "human_takeover": False}


@router.post("/conversations/{conversation_id}/close")
def close(
    conversation_id: str,
    db: Session = Depends(get_db),
) -> dict:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conversation.status = "closed"
    conversation.human_takeover = False
    conversation.resolved_at = datetime.utcnow()
    db.commit()
    return {"conversation_id": conversation_id, "status": "closed"}
