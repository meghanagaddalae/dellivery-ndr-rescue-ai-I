"""Idempotent TMS outcome write-back and timeline creation."""

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.tms_client import TMSClient, TMSError
from app.models.safety import CustomerOptOut
from app.models.timeline import IdempotencyRecord, ShipmentTimeline


class TMSWritebackFailure(Exception):
    """A write did not reach a verified completed state."""

    def __init__(
        self,
        message: str,
        *,
        operation_key: str,
        uncertain: bool,
    ) -> None:
        super().__init__(message)
        self.operation_key = operation_key
        self.uncertain = uncertain


class TMSWritebackService:
    """Execute and reconcile one idempotent conversation outcome."""

    def __init__(
        self,
        db: Session,
        tms: TMSClient,
        conversation_id: str,
    ) -> None:
        self.db = db
        self.tms = tms
        self.conversation_id = conversation_id

    def prepare(
        self,
        awb: str,
        outcome_type: str,
        outcome_data: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Normalize and key an outcome before it is durably queued."""

        prepared_data = dict(outcome_data or {})
        if outcome_type == "reattempt_scheduled" and not prepared_data.get("date"):
            candidate = datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=1)
            while candidate.weekday() == 6:
                candidate += timedelta(days=1)
            prepared_data["date"] = candidate.isoformat()

        return (
            self.operation_key(awb, outcome_type, prepared_data),
            prepared_data,
        )

    def operation_key(
        self,
        awb: str,
        outcome_type: str,
        outcome_data: dict[str, Any],
    ) -> str:
        canonical = json.dumps(
            {"awb": awb, "outcome": outcome_type, "data": outcome_data},
            sort_keys=True,
            separators=(",", ":"),
        )
        return f"{self.conversation_id}:{outcome_type}:{canonical}"

    def get_existing(
        self,
        awb: str,
        outcome_type: str,
        outcome_data: dict[str, Any],
    ) -> IdempotencyRecord | None:
        key = self.operation_key(awb, outcome_type, outcome_data)
        return self.db.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.operation_key == key,
                IdempotencyRecord.scope == "eval-tms-write",
            )
        ).scalar_one_or_none()

    async def execute(
        self,
        *,
        awb: str,
        previous_state: str | None,
        outcome_type: str,
        outcome_data: dict[str, Any] | None = None,
        operation_key: str | None = None,
    ) -> dict[str, Any]:
        computed_key, prepared_data = self.prepare(
            awb,
            outcome_type,
            outcome_data,
        )
        key = operation_key or computed_key
        if key != computed_key:
            raise ValueError("Operation key does not match the requested outcome")

        record = self.db.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.operation_key == key,
                IdempotencyRecord.scope == "eval-tms-write",
            )
        ).scalar_one_or_none()

        if record is not None and record.status == "completed":
            return {
                "verified": True,
                "deduplicated": True,
                "operation_key": key,
            }
        if record is not None and record.status == "failed":
            raise TMSWritebackFailure(
                record.error_payload or "The TMS rejected this operation.",
                operation_key=key,
                uncertain=False,
            )

        is_new_operation = record is None
        if record is None:
            record = IdempotencyRecord(
                operation_key=key,
                scope="eval-tms-write",
                awb=awb,
                action_type=outcome_type,
                status="pending",
                request_payload=json.dumps(
                    {
                        "outcome_type": outcome_type,
                        "outcome_data": prepared_data,
                        "previous_state": previous_state,
                    },
                    sort_keys=True,
                    default=str,
                ),
            )
            self.db.add(record)
            self.db.flush()
            self.db.commit()

        if not is_new_operation:
            try:
                current_shipment = await self.tms.get_shipment(awb)
            except TMSError as exc:
                record.status = "uncertain"
                record.error_payload = str(exc)
                record.completed_at = datetime.now(timezone.utc)
                self.db.commit()
                raise TMSWritebackFailure(
                    str(exc),
                    operation_key=key,
                    uncertain=True,
                ) from exc

            if self._matches_outcome(
                current_shipment,
                outcome_type,
                prepared_data,
            ):
                result = {
                    "verified": True,
                    "reconciled": True,
                    "state": current_shipment,
                }
                self._complete_record(
                    record,
                    result,
                    operation_key=key,
                    awb=awb,
                    previous_state=previous_state,
                    outcome_type=outcome_type,
                )
                return {
                    "verified": True,
                    "deduplicated": True,
                    "operation_key": key,
                    "tms_result": result,
                }

            error = (
                "The TMS shipment state did not confirm the prior write; "
                "the write was not repeated."
            )
            record.status = "uncertain"
            record.error_payload = error
            record.completed_at = datetime.now(timezone.utc)
            self.db.commit()
            raise TMSWritebackFailure(
                error,
                operation_key=key,
                uncertain=True,
            )

        try:
            tms_result = await self._perform_write(
                awb=awb,
                outcome_type=outcome_type,
                outcome_data=prepared_data,
                operation_key=key,
            )
        except TMSError as exc:
            uncertain = exc.status_code is None or exc.status_code >= 500
            record.status = "uncertain" if uncertain else "failed"
            record.error_payload = str(exc)
            record.completed_at = datetime.now(timezone.utc)
            self.db.commit()
            raise TMSWritebackFailure(
                str(exc),
                operation_key=key,
                uncertain=uncertain,
            ) from exc

        if tms_result.get("verified") is not True:
            error = "TMS did not verify the requested shipment update."
            record.status = "uncertain"
            record.error_payload = error
            record.completed_at = datetime.now(timezone.utc)
            self.db.commit()
            raise TMSWritebackFailure(
                error,
                operation_key=key,
                uncertain=True,
            )

        self._complete_record(
            record,
            tms_result,
            operation_key=key,
            awb=awb,
            previous_state=previous_state,
            outcome_type=outcome_type,
        )
        return {
            "verified": True,
            "deduplicated": False,
            "operation_key": key,
            "tms_result": tms_result,
        }

    async def _perform_write(
        self,
        *,
        awb: str,
        outcome_type: str,
        outcome_data: dict[str, Any],
        operation_key: str,
    ) -> dict[str, Any]:
        if outcome_type == "reattempt_scheduled":
            return await self.tms.schedule_reattempt(
                awb,
                outcome_data["date"],
                outcome_data["slot"],
                "Customer confirmed re-attempt",
                idempotency_key=operation_key,
            )
        if outcome_type == "address_updated":
            return await self.tms.update_address(
                awb,
                line1=outcome_data["line1"],
                landmark=outcome_data.get("landmark", ""),
                city=outcome_data.get("city", ""),
                pincode=outcome_data["pincode"],
                idempotency_key=operation_key,
            )
        if outcome_type == "switch_prepaid":
            return await self.tms.set_payment_mode(
                awb,
                mode="prepaid",
                idempotency_key=operation_key,
            )
        if outcome_type == "rto_confirmed":
            return await self.tms.confirm_rto(
                awb,
                reason="Customer refused delivery",
                idempotency_key=operation_key,
            )
        if outcome_type == "customer_opt_out":
            return await self.tms.opt_out(
                awb,
                idempotency_key=operation_key,
            )
        raise ValueError(f"Unsupported outcome type: {outcome_type}")

    @staticmethod
    def _matches_outcome(
        shipment: dict[str, Any],
        outcome_type: str,
        outcome_data: dict[str, Any],
    ) -> bool:
        status = str(shipment.get("status", "")).lower()
        if outcome_type == "reattempt_scheduled":
            return status in {"reattempt_scheduled", "scheduled", "rescheduled"}
        if outcome_type == "address_updated":
            return shipment.get("address") == {
                "line1": outcome_data["line1"],
                "landmark": outcome_data.get("landmark", ""),
                "city": outcome_data.get("city", ""),
                "pincode": outcome_data["pincode"],
            }
        if outcome_type == "switch_prepaid":
            return any(
                str(shipment.get(field, "")).strip().casefold()
                in {"prepaid", "prepaid_pending"}
                for field in ("payment_mode", "payment")
            )
        if outcome_type == "rto_confirmed":
            return status == "rto"
        if outcome_type == "customer_opt_out":
            return (
                shipment.get("customer_opted_out") is True
                or shipment.get("opted_out") is True
            )
        return False

    def _complete_record(
        self,
        record: IdempotencyRecord,
        result: dict[str, Any],
        *,
        operation_key: str,
        awb: str,
        previous_state: str | None,
        outcome_type: str,
    ) -> None:
        record.status = "completed"
        record.response_payload = json.dumps(
            result,
            sort_keys=True,
            default=str,
        )
        record.error_payload = None
        record.completed_at = datetime.now(timezone.utc)

        timeline = ShipmentTimeline(
            awb=awb,
            event_type="tms_writeback",
            timestamp=datetime.now(timezone.utc),
            previous_state=previous_state,
            new_state={
                "reattempt_scheduled": "reattempt_scheduled",
                "address_updated": "address_updated",
                "switch_prepaid": "prepaid_pending",
                "rto_confirmed": "rto",
                "customer_opt_out": "customer_opt_out",
            }[outcome_type],
            action_taken=outcome_type,
            conversation_id=self.conversation_id,
            writeback_result=json.dumps(
                {
                    "operation_key": operation_key,
                    "result": result,
                },
                sort_keys=True,
                default=str,
            ),
        )
        self.db.add(timeline)

        if outcome_type == "customer_opt_out":
            existing_opt_out = self.db.get(CustomerOptOut, awb)
            if existing_opt_out is None:
                self.db.add(
                    CustomerOptOut(
                        awb=awb,
                        opt_out_keyword="STOP",
                        reason="Customer requested no further automated messages",
                        automated_messages_disabled=True,
                    )
                )
        self.db.flush()
