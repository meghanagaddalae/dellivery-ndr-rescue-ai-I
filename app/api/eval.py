"""Mandatory external evaluation API contracts."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.integrations.tms_client import (
    TMSClient,
    TMSAuthenticationError,
    TMSError,
)
from app.schemas.eval import (
    EvaluationConversationRequest,
    EvaluationMessageRequest,
    EvaluationMessageResponse,
)
from app.services.conversation_service import ConversationService


router = APIRouter(prefix="/api/eval", tags=["evaluation"])


def require_eval_api() -> None:
    if not get_settings().eval_api_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Evaluation API is not enabled",
        )


def extract_ndr_payload(payload: dict) -> dict:
    """Normalize documented item and shipment payload shapes."""

    if isinstance(payload.get("items"), list) and payload["items"]:
        item = payload["items"][0]
        if isinstance(item, dict):
            return item
    if isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload


@router.post("/conversations")
async def start_evaluation_conversation(
    request: EvaluationConversationRequest,
    db: Session = Depends(get_db),
) -> dict:
    require_eval_api()

    tms = TMSClient(request.tms_api_key)
    try:
        ndr_payload = await tms.get_ndr_events(awb=request.awb)
        ndr_payload = extract_ndr_payload(ndr_payload)
        shipment_payload = await tms.get_shipment(request.awb)
        combined_payload = dict(shipment_payload)
        for key, value in ndr_payload.items():
            if key not in combined_payload or combined_payload[key] is None:
                combined_payload[key] = value
    except TMSAuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid TMS API key",
        ) from exc
    except TMSError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "error": str(exc),
                "tms_status_code": exc.status_code,
            },
        ) from exc

    service = ConversationService(db)
    conversation_id, messages = await service.start(
        awb=request.awb,
        tms_api_key=request.tms_api_key,
        shipment_payload=combined_payload,
    )

    return {
        "conversation_id": conversation_id,
        "messages": [{"text": text} for text in messages],
    }


@router.post("/conversations/{conversation_id}/messages")
async def continue_evaluation_conversation(
    conversation_id: str,
    request: EvaluationMessageRequest,
    db: Session = Depends(get_db),
) -> dict:
    require_eval_api()

    conversation = db.get(
        __import__("app.models.conversation", fromlist=["Conversation"]).Conversation,
        conversation_id,
    )
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    service = ConversationService(db)
    try:
        from app.models.conversation import Conversation

        conversation = db.get(Conversation, conversation_id)
        if conversation is None:
            raise LookupError("Conversation not found")

        from sqlalchemy import select
        from app.models.safety import CustomerOptOut

        opt_out = db.execute(
            select(CustomerOptOut).where(
                CustomerOptOut.awb == conversation.awb
            )
        ).scalar_one_or_none()
        if opt_out is not None:
            if conversation.state == "writeback_pending":
                from app.services.secret_service import decrypt_secret

                tms_api_key = (
                    decrypt_secret(conversation.tms_api_key_encrypted)
                    if conversation.tms_api_key_encrypted
                    else None
                )
                if tms_api_key:
                    await service.reconcile_pending_opt_out(
                        conversation_id=conversation_id,
                        tms_api_key=tms_api_key,
                    )
            return {"messages": [{"text": "This conversation is closed."}]}

        if conversation.status in {"resolved", "closed", "opted_out"}:
            if conversation.status in {"resolved", "closed"}:
                from app.services.secret_service import decrypt_secret

                tms_api_key = (
                    decrypt_secret(conversation.tms_api_key_encrypted)
                    if conversation.tms_api_key_encrypted
                    else None
                )
                if tms_api_key:
                    recovered_messages = (
                        await service.reconcile_terminal_prepaid_link(
                            conversation_id=conversation_id,
                            tms_api_key=tms_api_key,
                            text=request.text,
                        )
                    )
                    if recovered_messages is not None:
                        return {
                            "messages": [
                                {"text": text} for text in recovered_messages
                            ]
                        }
            return {"messages": [{"text": "This conversation is closed."}]}

        from app.models.shipment import Shipment
        from app.services.secret_service import decrypt_secret

        tms_api_key = None
        if conversation.tms_api_key_encrypted:
            tms_api_key = decrypt_secret(conversation.tms_api_key_encrypted)

        if not tms_api_key:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="TMS API key is not associated with this conversation",
            )

        replies = await service.continue_conversation(
            conversation_id=conversation_id,
            text=request.text,
            tms_api_key=tms_api_key,
        )
    except TMSError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"error": str(exc), "tms_status_code": exc.status_code},
        ) from exc

    return {"messages": [{"text": text} for text in replies]}
