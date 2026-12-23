"""Coordinates database conversation state and outcome processing."""

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.orchestrator import ConversationOrchestrator
from app.agent.safety import detect_language, detect_stop, mask_pii
from app.config import get_settings
from app.integrations.tms_client import TMSClient, TMSError
from app.models.conversation import Conversation, ConversationMessage
from app.models.outcome import StructuredOutcome
from app.models.safety import CustomerOptOut
from app.models.shipment import Shipment
from app.models.timeline import IdempotencyRecord
from app.services.tms_writeback_service import (
    TMSWritebackFailure,
    TMSWritebackService,
)
from app.services.secret_service import decrypt_secret, encrypt_secret


class ConversationService:
    """Start and continue persisted customer conversations."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.orchestrator = ConversationOrchestrator()

    async def start(
        self,
        *,
        awb: str,
        tms_api_key: str,
        shipment_payload: dict,
    ) -> tuple[str, list[str]]:
        shipment = self.db.get(Shipment, awb)
        if shipment is None:
            shipment = Shipment(
                awb=awb,
                current_status=str(shipment_payload.get("status", "ndr")),
                ndr_reason=str(
                    shipment_payload.get("reason_code")
                    or shipment_payload.get("reason")
                    or "FAILED_DELIVERY"
                ),
                language=str(shipment_payload.get("language", "english")).lower(),
                customer_name=shipment_payload.get("customer_name"),
            )
            self.db.add(shipment)
        else:
            shipment.current_status = str(
                shipment_payload.get("status", shipment.current_status)
            )

        reason_code = (
            shipment_payload.get("reason_code")
            or shipment_payload.get("reason")
            or shipment.ndr_reason
            or "FAILED_DELIVERY"
        )
        language = str(
            shipment_payload.get("language") or shipment.language or "english"
        ).lower()
        if language not in {"english", "hindi", "hinglish", "tamil"}:
            language = "english"

        existing = self.db.execute(
            select(Conversation).where(
                Conversation.awb == awb,
                Conversation.status.in_(["in_progress", "pending"]),
            ).order_by(Conversation.started_at.desc())
        ).scalars().first()

        if existing is not None:
            conversation = existing
            conversation.tms_api_key_encrypted = encrypt_secret(tms_api_key)
        else:
            conversation = Conversation(
                id=str(uuid.uuid4()),
                awb=awb,
                status="in_progress",
                language=language,
                reason_code=str(reason_code),
                state="collect_intent",
                state_data="{}",
                tms_api_key_encrypted=encrypt_secret(tms_api_key),
            )
            self.db.add(conversation)
            self.db.flush()

            initial = self.orchestrator.start(str(reason_code), language)
            conversation.state = initial.state
            for text in initial.messages:
                self.db.add(
                    ConversationMessage(
                        conversation_id=conversation.id,
                        sender="agent",
                        text=text,
                        masked_text=mask_pii(text),
                    )
                )

            self.db.commit()

        return conversation.id, [
            message.text
            for message in self.db.execute(
                select(ConversationMessage)
                .where(
                    ConversationMessage.conversation_id == conversation.id,
                    ConversationMessage.sender == "agent",
                )
                .order_by(ConversationMessage.created_at.desc())
                .limit(1)
            ).scalars()
        ]

    async def continue_conversation(
        self,
        *,
        conversation_id: str,
        text: str,
        tms_api_key: str,
    ) -> list[str]:
        conversation = self.db.get(Conversation, conversation_id)
        if conversation is None:
            raise LookupError("Conversation not found")

        if conversation.status in {"closed", "resolved", "opted_out"}:
            if conversation.status in {"closed", "resolved"}:
                recovered_messages = await self.reconcile_terminal_prepaid_link(
                    conversation_id=conversation_id,
                    tms_api_key=tms_api_key,
                    text=text,
                )
                if recovered_messages is not None:
                    return recovered_messages
            return ["This conversation is closed."]

        if conversation.tms_api_key_encrypted:
            tms_api_key = decrypt_secret(conversation.tms_api_key_encrypted)

        stop_requested = detect_stop(text)
        if conversation.human_takeover and not stop_requested:
            self._add_message(conversation.id, "customer", text)
            self.db.commit()
            return ["This conversation is with a human operator."]

        self._add_message(conversation.id, "customer", text)
        conversation.last_customer_message_at = datetime.now(timezone.utc)

        detected_language = detect_language(text)
        if detected_language in {"hindi", "hinglish", "tamil"}:
            conversation.language = detected_language

        context = self._load_state_data(conversation)
        pending_operations = context.get("pending_writebacks", [])

        if pending_operations and not stop_requested:
            self.db.commit()
            return await self._process_pending_writeback(
                conversation,
                pending_operations[0],
                tms_api_key,
            )

        if conversation.state == "payment_pending" and not stop_requested:
            if context.get("payment_link_recovered") is True:
                message = self._payment_status_reminder(conversation.language)
            else:
                message = self._payment_pending_reminder(
                    conversation.language,
                    context.get("payment_url"),
                )
            self._add_agent_messages(conversation.id, [message])
            self.db.commit()
            return [message]

        if conversation.state == "payment_link_pending" and not stop_requested:
            self.db.commit()
            messages = await self._reconcile_prepaid_payment_link(
                conversation,
                tms_api_key,
            )
            if messages is not None:
                return messages
            message = self._payment_link_unavailable_message(
                conversation.language
            )
            self._add_agent_messages(conversation.id, [message])
            self.db.commit()
            return [message]

        pincode_to_validate = None
        if conversation.state == "collect_address_pincode":
            pincode_to_validate = self.orchestrator.state_machine.extract_pincode(
                text
            )
            if pincode_to_validate is not None:
                for field in ("pincode", "validated_pincode", "city", "landmark"):
                    context.pop(field, None)
        elif conversation.state in {
            "collect_city",
            "collect_landmark",
            "confirm_address",
        }:
            stored_pincode = context.get("pincode")
            if (
                isinstance(stored_pincode, str)
                and context.get("validated_pincode") != stored_pincode
            ):
                pincode_to_validate = stored_pincode

        if pincode_to_validate is not None and not stop_requested:
            try:
                pincode_response = await TMSClient(tms_api_key).get_pincode(
                    pincode_to_validate
                )
            except TMSError:
                return self._reject_unverified_pincode(
                    conversation,
                    context,
                    "unavailable",
                )

            pincode_status = self._pincode_validation_status(
                pincode_response,
                pincode_to_validate,
            )
            if pincode_status is not True:
                return self._reject_unverified_pincode(
                    conversation,
                    context,
                    "rejected" if pincode_status is False else "unavailable",
                )

            context["pincode"] = pincode_to_validate
            context["validated_pincode"] = pincode_to_validate

        previous_state = conversation.state
        if stop_requested and conversation.human_takeover:
            result = self.orchestrator.state_machine.process(
                reason_code=conversation.reason_code or "FAILED_DELIVERY",
                language=conversation.language,
                state=conversation.state,
                text=text,
                context=context,
            )
        else:
            result = await self.orchestrator.process(
                reason_code=conversation.reason_code or "FAILED_DELIVERY",
                language=conversation.language,
                state=conversation.state,
                text=text,
                context=context,
                human_takeover=conversation.human_takeover,
            )

        conversation.language = result.language
        if result.outcome_data is not None:
            context.update(result.outcome_data)

        if not result.outcome_type or result.outcome_type == "abuse_closed":
            conversation.state = result.state
            conversation.state_data = json.dumps(
                context,
                sort_keys=True,
                default=str,
            )
            if result.closed:
                conversation.status = "resolved"
                conversation.resolved_at = datetime.now(timezone.utc)
            self._add_agent_messages(conversation.id, result.messages)
            self.db.commit()
            return result.messages

        shipment = self.db.get(Shipment, conversation.awb)
        previous_status = shipment.current_status if shipment else previous_state
        writeback = TMSWritebackService(
            self.db,
            TMSClient(tms_api_key),
            conversation.id,
        )
        operation_key, prepared_data = writeback.prepare(
            conversation.awb,
            result.outcome_type,
            result.outcome_data,
        )
        pending = {
            "operation_key": operation_key,
            "outcome_type": result.outcome_type,
            "outcome_data": prepared_data,
            "previous_state": previous_status,
            "final_state": result.state,
            "success_messages": (
                [] if conversation.human_takeover else result.messages
            ),
            "language": result.language,
            "opt_out": result.opt_out,
        }

        if stop_requested:
            pending_operations = [
                operation
                for operation in pending_operations
                if operation.get("operation_key") != operation_key
            ]
            pending_operations.insert(0, pending)
        else:
            pending_operations.append(pending)
        context["pending_writebacks"] = pending_operations
        conversation.state = "writeback_pending"
        conversation.status = "pending"
        conversation.resolved_at = None
        conversation.state_data = json.dumps(
            context,
            sort_keys=True,
            default=str,
        )

        if result.opt_out and self.db.get(CustomerOptOut, conversation.awb) is None:
            self.db.add(
                CustomerOptOut(
                    awb=conversation.awb,
                    opt_out_keyword="STOP",
                    reason="Customer requested no further automated messages",
                    automated_messages_disabled=True,
                )
            )

        self.db.commit()
        return await self._process_pending_writeback(
            conversation,
            pending,
            tms_api_key,
            suppress_reply=conversation.human_takeover,
        )

    async def reconcile_pending_opt_out(
        self,
        *,
        conversation_id: str,
        tms_api_key: str,
    ) -> None:
        """Reconcile a queued STOP write without sending another reply."""

        conversation = self.db.get(Conversation, conversation_id)
        if conversation is None or conversation.state != "writeback_pending":
            return

        pending_operations = self._load_state_data(conversation).get(
            "pending_writebacks",
            [],
        )
        if not pending_operations:
            return

        pending = pending_operations[0]
        if pending.get("outcome_type") != "customer_opt_out":
            return

        await self._process_pending_writeback(
            conversation,
            pending,
            tms_api_key,
            suppress_reply=True,
        )

    async def _process_pending_writeback(
        self,
        conversation: Conversation,
        pending: dict[str, Any],
        tms_api_key: str,
        *,
        suppress_reply: bool = False,
    ) -> list[str]:
        writeback = TMSWritebackService(
            self.db,
            TMSClient(tms_api_key),
            conversation.id,
        )
        try:
            result = await writeback.execute(
                awb=conversation.awb,
                previous_state=pending.get("previous_state"),
                outcome_type=pending["outcome_type"],
                outcome_data=pending["outcome_data"],
                operation_key=pending["operation_key"],
            )
        except TMSWritebackFailure:
            failure_message = self._writeback_failure_message(
                pending.get("language", conversation.language),
                pending["outcome_type"],
            )
            if not suppress_reply:
                self._add_agent_messages(conversation.id, [failure_message])
                self.db.commit()
                return [failure_message]
            return []

        if result.get("verified") is not True:
            failure_message = self._writeback_failure_message(
                pending.get("language", conversation.language),
                pending["outcome_type"],
            )
            if not suppress_reply:
                self._add_agent_messages(conversation.id, [failure_message])
                self.db.commit()
                return [failure_message]
            return []

        tms_result = result.get("tms_result")
        payment_url = None
        if pending["outcome_type"] == "switch_prepaid":
            payment_url = self._extract_payment_url(tms_result)
            if payment_url is None:
                try:
                    current_shipment = await writeback.tms.get_shipment(
                        conversation.awb
                    )
                except TMSError:
                    current_shipment = None

                if (
                    isinstance(current_shipment, dict)
                    and TMSWritebackService._matches_outcome(
                        current_shipment,
                        "switch_prepaid",
                        pending["outcome_data"],
                    )
                ):
                    payment_url = self._extract_payment_url(current_shipment)
                    if payment_url is not None:
                        tms_result = current_shipment

        success_messages = self._complete_pending_writeback(
            conversation,
            pending,
            tms_result=tms_result,
            payment_url=payment_url,
        )
        if suppress_reply:
            return []
        return success_messages

    async def reconcile_terminal_prepaid_link(
        self,
        *,
        conversation_id: str,
        tms_api_key: str,
        text: str = "",
    ) -> list[str] | None:
        """Recover a missing prepaid link for a completed terminal operation."""

        conversation = self.db.get(Conversation, conversation_id)
        if (
            conversation is None
            or conversation.status not in {"closed", "resolved"}
            or conversation.state != "closed"
            or detect_stop(text)
        ):
            return None
        return await self._reconcile_prepaid_payment_link(
            conversation,
            tms_api_key,
        )

    async def _reconcile_prepaid_payment_link(
        self,
        conversation: Conversation,
        tms_api_key: str,
    ) -> list[str] | None:
        if conversation.human_takeover:
            return None
        if self.db.get(CustomerOptOut, conversation.awb) is not None:
            return None

        existing_records = self.db.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.scope == "eval-tms-write",
                IdempotencyRecord.awb == conversation.awb,
                IdempotencyRecord.action_type == "switch_prepaid",
                IdempotencyRecord.status == "completed",
            )
        ).scalars()
        operation_prefix = f"{conversation.id}:switch_prepaid:"
        matching_record = None
        outcome_data = None
        for existing_record in existing_records:
            if not existing_record.operation_key.startswith(operation_prefix):
                continue
            try:
                request_payload = json.loads(
                    existing_record.request_payload or "{}"
                )
            except json.JSONDecodeError:
                continue
            if not isinstance(request_payload, dict):
                continue
            requested_data = request_payload.get("outcome_data")
            if (
                request_payload.get("outcome_type") == "switch_prepaid"
                and isinstance(requested_data, dict)
                and requested_data.get("payment_mode") == "prepaid"
            ):
                matching_record = existing_record
                outcome_data = requested_data
                break

        if matching_record is None or outcome_data is None:
            return None

        previous_status = conversation.status
        previous_state = conversation.state
        previous_state_data = conversation.state_data
        self.db.commit()

        current_shipment = await TMSClient(tms_api_key).get_shipment(
            conversation.awb
        )

        if not self._is_prepaid_pending_shipment(current_shipment):
            return None

        payment_url = self._extract_payment_url(current_shipment)
        context = self._load_state_data(conversation)
        context["payment_status"] = "pending"
        context["payment_link_recovered"] = payment_url is not None
        if payment_url is not None:
            context["payment_url"] = payment_url
            context.pop("payment_link_unavailable_notice_sent", None)
            replies = []
            next_state = "payment_pending"
        else:
            context.pop("payment_url", None)
            replies = (
                []
                if context.get("payment_link_unavailable_notice_sent") is True
                else [
                    self._payment_link_unavailable_message(
                        conversation.language
                    )
                ]
            )
            context["payment_link_unavailable_notice_sent"] = True
            next_state = "payment_link_pending"

        next_state_data = json.dumps(context, sort_keys=True, default=str)
        statement = update(Conversation).where(
            Conversation.id == conversation.id,
            Conversation.status == previous_status,
            Conversation.state == previous_state,
        )
        if previous_state_data is None:
            statement = statement.where(Conversation.state_data.is_(None))
        else:
            statement = statement.where(
                Conversation.state_data == previous_state_data
            )
        result = self.db.execute(
            statement.values(
                status="pending",
                state=next_state,
                state_data=next_state_data,
                resolved_at=None,
            ).execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.rollback()
            return []

        conversation.status = "pending"
        conversation.state = next_state
        conversation.state_data = next_state_data
        conversation.resolved_at = None
        self._update_shipment_status(conversation.awb, "switch_prepaid")
        self._save_structured_outcome(
            conversation,
            "switch_prepaid",
            outcome_data,
        )
        if payment_url is not None:
            existing_agent_messages = self.db.execute(
                select(ConversationMessage.text).where(
                    ConversationMessage.conversation_id == conversation.id,
                    ConversationMessage.sender == "agent",
                )
            ).scalars()
            if not any(
                payment_url in message for message in existing_agent_messages
            ):
                replies = [
                    self._payment_link_message(
                        conversation.language,
                        payment_url,
                    )
                ]
        self._add_agent_messages(conversation.id, replies)
        try:
            self.db.commit()
        except SQLAlchemyError:
            self.db.rollback()
            raise
        return replies

    @staticmethod
    def _is_prepaid_pending_shipment(shipment: Any) -> bool:
        return isinstance(shipment, dict) and any(
            str(shipment.get(field, "")).strip().casefold()
            == "prepaid_pending"
            for field in ("payment_mode", "payment")
        )

    @staticmethod
    def _pincode_validation_status(
        response: Any,
        requested_pincode: str,
    ) -> bool | None:
        if (
            not isinstance(response, dict)
            or response.get("pincode") != requested_pincode
        ):
            return None

        valid = response.get("valid")
        serviceable = response.get("serviceable")
        if valid is False or serviceable is False:
            return False
        if valid is True and serviceable is True:
            return True
        return None

    def _reject_unverified_pincode(
        self,
        conversation: Conversation,
        context: dict[str, Any],
        reason: str,
    ) -> list[str]:
        for field in ("pincode", "validated_pincode", "city", "landmark"):
            context.pop(field, None)
        conversation.state = "collect_address_pincode"
        conversation.state_data = json.dumps(
            context,
            sort_keys=True,
            default=str,
        )
        message = self._pincode_validation_message(
            conversation.language,
            reason,
        )
        self._add_agent_messages(conversation.id, [message])
        self.db.commit()
        return [message]

    @staticmethod
    def _pincode_validation_message(language: str, reason: str) -> str:
        if reason == "rejected":
            return {
                "hindi": (
                    "Yeh pincode invalid hai ya is par delivery serviceable nahi "
                    "hai. Kripya doosra 6-digit pincode dein."
                ),
                "hinglish": (
                    "Yeh pincode invalid ya non-serviceable hai. Kripya doosra "
                    "6-digit pincode bhejein."
                ),
                "tamil": (
                    "இந்த அஞ்சல் குறியீடு தவறானது அல்லது டெலிவரி சேவை இல்லை. "
                    "வேறு 6 இலக்க அஞ்சல் குறியீட்டை வழங்கவும்."
                ),
            }.get(
                language,
                "That pincode is invalid or not serviceable. Please provide "
                "another six-digit pincode.",
            )
        return {
            "hindi": (
                "Abhi is pincode ko verify nahi kar paaye. Kripya verify karne "
                "ke liye 6-digit pincode dobara bhejein."
            ),
            "hinglish": (
                "Abhi pincode verify nahi ho paaya. Retry ke liye 6-digit "
                "pincode dobara bhejein."
            ),
            "tamil": (
                "இந்த அஞ்சல் குறியீட்டை இப்போது சரிபார்க்க முடியவில்லை. "
                "மீண்டும் முயற்சிக்க 6 இலக்க குறியீட்டை அனுப்புங்கள்."
            ),
        }.get(
            language,
            "I couldn't verify that pincode right now. Please send the "
            "six-digit pincode again to retry.",
        )

    def _complete_pending_writeback(
        self,
        conversation: Conversation,
        pending: dict[str, Any],
        *,
        tms_result: Any = None,
        payment_url: str | None = None,
    ) -> list[str]:
        outcome_type = pending["outcome_type"]
        outcome_data = pending["outcome_data"]
        context = self._load_state_data(conversation)
        pending_operations = context.get("pending_writebacks", [])
        remaining = [
            operation
            for operation in pending_operations
            if operation.get("operation_key") != pending["operation_key"]
        ]

        if outcome_type == "switch_prepaid":
            payment_url = payment_url or self._extract_payment_url(tms_result)
            self._update_shipment_status(conversation.awb, outcome_type)
            self._save_structured_outcome(
                conversation,
                outcome_type,
                outcome_data,
            )
            if payment_url is None:
                conversation.state = "payment_link_pending"
                conversation.status = "pending"
                conversation.resolved_at = None
                context["pending_writebacks"] = pending_operations
                success_messages = [
                    self._payment_link_unavailable_message(
                        pending.get("language", conversation.language)
                    )
                ]
            else:
                context["payment_url"] = payment_url
                context["payment_status"] = "pending"
                if remaining:
                    context["pending_writebacks"] = remaining
                    conversation.state = "writeback_pending"
                else:
                    context.pop("pending_writebacks", None)
                    conversation.state = "payment_pending"
                conversation.status = "pending"
                conversation.resolved_at = None
                success_messages = [
                    self._payment_link_message(
                        pending.get("language", conversation.language),
                        payment_url,
                    )
                ]
        else:
            self._save_structured_outcome(
                conversation,
                outcome_type,
                outcome_data,
            )
            self._update_shipment_status(conversation.awb, outcome_type)
        if remaining:
            if outcome_type != "switch_prepaid":
                context["pending_writebacks"] = remaining
                conversation.state = "writeback_pending"
                conversation.status = "pending"
                conversation.resolved_at = None
        elif outcome_type != "switch_prepaid":
            context.pop("pending_writebacks", None)
            conversation.state = pending.get("final_state", "closed")
            conversation.status = (
                "opted_out"
                if outcome_type == "customer_opt_out"
                else "resolved"
            )
            conversation.resolved_at = datetime.now(timezone.utc)
        conversation.state_data = json.dumps(
            context,
            sort_keys=True,
            default=str,
        )

        if outcome_type != "switch_prepaid":
            success_messages = pending.get("success_messages", [])
        self._add_agent_messages(conversation.id, success_messages)
        try:
            self.db.commit()
        except SQLAlchemyError:
            self.db.rollback()
            raise
        return success_messages

    @staticmethod
    def _extract_payment_url(
        tms_result: Any,
        allowed_hosts: list[str] | None = None,
    ) -> str | None:
        configured_hosts = (
            get_settings().payment_link_allowed_hosts
            if allowed_hosts is None
            else allowed_hosts
        )
        approved_hosts = {
            host.strip().casefold()
            for host in configured_hosts
            if host.strip()
        }
        if not approved_hosts:
            return None

        urls: list[str] = []

        def visit(value: Any) -> None:
            if isinstance(value, dict):
                event_name = next(
                    (
                        str(value.get(key, "")).strip().upper()
                        for key in ("event_type", "event", "type")
                        if str(value.get(key, "")).strip().upper()
                        == "PAYMENT_LINK_SENT"
                    ),
                    None,
                )
                detail = value.get("detail")
                if event_name == "PAYMENT_LINK_SENT" and isinstance(detail, str):
                    for match in re.findall(r"https?://[^\s<>\"']+", detail):
                        candidate = match.rstrip(".,;:!?)]}")
                        try:
                            parsed = urlsplit(candidate)
                            port = parsed.port
                        except ValueError:
                            continue
                        hostname = parsed.hostname
                        if (
                            parsed.scheme.casefold() == "https"
                            and hostname
                            and hostname.casefold() in approved_hosts
                            and not hostname.endswith(".")
                            and not parsed.username
                            and not parsed.password
                            and port in {None, 443}
                        ):
                            urls.append(candidate)
                for child in value.values():
                    visit(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    visit(child)

        visit(tms_result)
        return urls[-1] if urls else None

    @staticmethod
    def _payment_link_message(language: str, payment_url: str) -> str:
        return {
            "hindi": (
                f"Yeh aapka prepaid payment link hai: {payment_url}. Payment "
                "abhi confirm nahi hua hai."
            ),
            "hinglish": (
                f"Prepaid payment ke liye yeh link use karein: {payment_url}. "
                "Payment abhi confirm nahi hua hai."
            ),
            "tamil": (
                f"முன்பணம் செலுத்த இந்த இணைப்பைப் பயன்படுத்தவும்: {payment_url}. "
                "கட்டணம் இன்னும் உறுதிப்படுத்தப்படவில்லை."
            ),
        }.get(
            language,
            f"Use this prepaid payment link: {payment_url}. Payment is not "
            "confirmed yet.",
        )

    @classmethod
    def _payment_pending_reminder(
        cls,
        language: str,
        payment_url: Any,
    ) -> str:
        if isinstance(payment_url, str):
            verified_url = cls._extract_payment_url({
                "event": "PAYMENT_LINK_SENT",
                "detail": payment_url,
            })
            if verified_url is not None:
                return cls._payment_link_message(language, verified_url)
        return cls._payment_link_unavailable_message(language)

    @staticmethod
    def _payment_status_reminder(language: str) -> str:
        return {
            "hindi": (
                "Aapka payment abhi pending hai. Payment ki pushti abhi nahi "
                "hui hai."
            ),
            "hinglish": (
                "Aapka payment abhi pending hai; payment confirm nahi hua hai."
            ),
            "tamil": (
                "உங்கள் கட்டணம் நிலுவையில் உள்ளது; அது இன்னும் உறுதிப்படுத்தப்படவில்லை."
            ),
        }.get(
            language,
            "Your payment is still pending; it has not been confirmed yet.",
        )

    @staticmethod
    def _payment_link_unavailable_message(language: str) -> str:
        return {
            "hindi": (
                "Payment link abhi uplabdh nahi hai. Payment confirm nahi hua "
                "hai; aapki request pending rahegi."
            ),
            "hinglish": (
                "Payment link abhi available nahi hai. Payment confirm nahi "
                "hua; aapki request pending rahegi."
            ),
            "tamil": (
                "கட்டண இணைப்பு இன்னும் கிடைக்கவில்லை. கட்டணம் உறுதிப்படுத்தப்படவில்லை; "
                "உங்கள் கோரிக்கை நிலுவையில் இருக்கும்."
            ),
        }.get(
            language,
            "A payment link is not available yet. Payment is not confirmed, and "
            "your request remains pending.",
        )

    def _save_structured_outcome(
        self,
        conversation: Conversation,
        outcome_type: str,
        outcome_data: dict[str, Any],
    ) -> None:
        existing = self.db.execute(
            select(StructuredOutcome).where(
                StructuredOutcome.conversation_id == conversation.id,
                StructuredOutcome.outcome_type == outcome_type,
                StructuredOutcome.delivery_date == outcome_data.get("date"),
                StructuredOutcome.delivery_slot == outcome_data.get("slot"),
                StructuredOutcome.address_line1 == outcome_data.get("line1"),
                StructuredOutcome.landmark == outcome_data.get("landmark"),
                StructuredOutcome.city == outcome_data.get("city"),
                StructuredOutcome.pincode == outcome_data.get("pincode"),
                StructuredOutcome.payment_mode == outcome_data.get("payment_mode"),
                StructuredOutcome.rto_reason == outcome_data.get("reason"),
            )
        ).scalar_one_or_none()
        if existing is not None:
            return

        self.db.add(
            StructuredOutcome(
                conversation_id=conversation.id,
                awb=conversation.awb,
                outcome_type=outcome_type,
                delivery_date=outcome_data.get("date"),
                delivery_slot=outcome_data.get("slot"),
                address_line1=outcome_data.get("line1"),
                landmark=outcome_data.get("landmark"),
                city=outcome_data.get("city"),
                pincode=outcome_data.get("pincode"),
                payment_mode=outcome_data.get("payment_mode"),
                rto_reason=outcome_data.get("reason"),
                confirmed=True,
            )
        )

    def _update_shipment_status(self, awb: str, outcome_type: str) -> None:
        shipment = self.db.get(Shipment, awb)
        if shipment is None:
            return
        shipment.current_status = {
            "rto_confirmed": "rto",
            "reattempt_scheduled": "reattempt_scheduled",
            "address_updated": "address_updated",
            "switch_prepaid": "prepaid_pending",
            "customer_opt_out": "customer_opt_out",
        }[outcome_type]

    @staticmethod
    def _load_state_data(conversation: Conversation) -> dict[str, Any]:
        try:
            data = json.loads(conversation.state_data or "{}")
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def _add_message(self, conversation_id: str, sender: str, text: str) -> None:
        self.db.add(
            ConversationMessage(
                conversation_id=conversation_id,
                sender=sender,
                text=text,
                masked_text=mask_pii(text),
            )
        )

    def _add_agent_messages(
        self,
        conversation_id: str,
        messages: list[str],
    ) -> None:
        for text in messages:
            self._add_message(conversation_id, "agent", text)

    @staticmethod
    def _writeback_failure_message(language: str, outcome_type: str) -> str:
        if outcome_type == "customer_opt_out":
            return {
                "hindi": (
                    "Aapka automated messages rokne ka request yahan record hai. "
                    "TMS update ki pushti abhi nahi hui."
                ),
                "hinglish": (
                    "Automated messages rokne ki request record ho gayi hai. "
                    "TMS update abhi confirm nahi hua."
                ),
                "tamil": (
                    "தானியங்கி செய்திகளை நிறுத்தும் கோரிக்கை பதிவு செய்யப்பட்டது. "
                    "TMS புதுப்பிப்பு இன்னும் உறுதிப்படுத்தப்படவில்லை."
                ),
            }.get(
                language,
                "Your request to stop automated messages is recorded locally. "
                "The TMS update is not yet confirmed.",
            )
        return {
            "hindi": (
                "Maangi gayi delivery update ki abhi pushti nahi ho paayi. "
                "Aapki request verify hone tak khuli rahegi."
            ),
            "hinglish": (
                "Requested delivery update abhi confirm nahi hua. "
                "Verify hone tak aapki request open rahegi."
            ),
            "tamil": (
                "கோரிய டெலிவரி புதுப்பிப்பு இன்னும் உறுதிப்படுத்தப்படவில்லை. "
                "சரிபார்க்கப்படும் வரை உங்கள் கோரிக்கை திறந்திருக்கும்."
            ),
        }.get(
            language,
            "I could not confirm the requested delivery update yet. "
            "Your request remains open while it is verified.",
        )
