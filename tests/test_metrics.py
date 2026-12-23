"""Rescue metrics count one shipment per AWB and exclude terminal outcomes."""

import json

from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from app.database import Base
from app.api.metrics import get_metrics
from app.models.conversation import Conversation
from app.models.outcome import StructuredOutcome
from app.models.shipment import Shipment


def test_prepaid_statuses_are_rescued_without_counting_duplicate_outcomes(
    tmp_path,
) -> None:
    engine = create_engine(
        URL.create("sqlite", database=str(tmp_path / "metrics.db")),
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    statuses = {
        "AWB-PREPAID-PENDING": "prepaid_pending",
        "AWB-PREPAID": "prepaid",
        "AWB-REATTEMPT": "reattempt_scheduled",
        "AWB-ADDRESS": "address_updated",
        "AWB-RTO": "rto",
        "AWB-OPT-OUT": "customer_opt_out",
        "AWB-NDR": "ndr",
    }

    try:
        with Session(engine) as session:
            session.add_all(
                Shipment(
                    awb=awb,
                    current_status=shipment_status,
                    language="english",
                )
                for awb, shipment_status in statuses.items()
            )
            session.flush()

            conversation = Conversation(
                id="prepaid-metrics-conversation",
                awb="AWB-PREPAID-PENDING",
                status="pending",
                language="english",
                reason_code="CUSTOMER_UNREACHABLE",
                state="payment_pending",
                state_data='{"payment_status":"pending"}',
            )
            session.add(conversation)
            session.flush()
            session.add_all([
                StructuredOutcome(
                    conversation_id=conversation.id,
                    awb=conversation.awb,
                    outcome_type="switch_prepaid",
                    payment_mode="prepaid",
                    confirmed=True,
                ),
                StructuredOutcome(
                    conversation_id=conversation.id,
                    awb=conversation.awb,
                    outcome_type="switch_prepaid",
                    payment_mode="prepaid",
                    confirmed=True,
                ),
            ])
            session.commit()

            metrics = get_metrics(session)
            persisted_status = session.get(
                Shipment,
                "AWB-PREPAID-PENDING",
            ).current_status
            payment_status = json.loads(
                session.get(
                    Conversation,
                    "prepaid-metrics-conversation",
                ).state_data
            )["payment_status"]

        assert metrics["total_ndr_shipments"] == 7
        assert metrics["rescued_shipments"] == 4
        assert metrics["rescue_percentage"] == 57.14
        assert set(metrics) == {
            "total_ndr_shipments",
            "contacted_customers",
            "resolved_conversations",
            "rescued_shipments",
            "rescue_percentage",
            "pending_conversations",
            "average_resolution_seconds",
        }
        assert payment_status == "pending"
        assert persisted_status == "prepaid_pending"
    finally:
        engine.dispose()
