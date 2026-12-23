"""Phase 6 operations dashboard API tests."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import app.api.auth as operations_auth
from app.main import app
from app.database import SessionLocal, init_db
from app.models.conversation import Conversation
from app.models.shipment import Shipment
from app.models.timeline import ShipmentTimeline


client = TestClient(app)
TEST_OPERATIONS_API_KEY = "test-operations-api-key"
AUTH_HEADERS = {"X-Operations-API-Key": TEST_OPERATIONS_API_KEY}


@pytest.fixture(autouse=True)
def configured_operations_api_key(monkeypatch) -> None:
    monkeypatch.setattr(
        operations_auth,
        "get_settings",
        lambda: SimpleNamespace(
            operations_api_key=SecretStr(TEST_OPERATIONS_API_KEY)
        ),
    )


def test_operations_filters_metrics_and_timeline() -> None:
    init_db()
    with SessionLocal() as session:
        existing = session.get(Shipment, "AWB-PHASE6")
        if existing is not None:
            session.delete(existing)
            session.commit()

        shipment = Shipment(
            awb="AWB-PHASE6",
            current_status="ndr",
            ndr_reason="CUSTOMER_UNREACHABLE",
            language="english",
        )
        conversation = Conversation(
            id="conversation-phase6",
            awb="AWB-PHASE6",
            status="in_progress",
            language="english",
            reason_code="CUSTOMER_UNREACHABLE",
            state="collect_intent",
        )
        session.add(shipment)
        session.add(conversation)
        session.flush()
        session.add(
            ShipmentTimeline(
                awb="AWB-PHASE6",
                event_type="conversation_started",
                timestamp=datetime.now(timezone.utc),
                previous_state="ndr",
                new_state="in_progress",
                action_taken="Started recovery conversation",
                conversation_id=conversation.id,
                writeback_result="not applicable",
            )
        )
        session.commit()

    filtered = client.get(
        "/api/operations/shipments",
        params={
            "awb": "AWB-PHASE6",
            "reason": "CUSTOMER_UNREACHABLE",
            "shipment_status": "ndr",
            "language": "english",
        },
        headers=AUTH_HEADERS,
    )
    assert filtered.status_code == 200
    assert filtered.json()[0]["awb"] == "AWB-PHASE6"

    conversation = client.get(
        "/api/operations/shipments/AWB-PHASE6/conversation",
        headers=AUTH_HEADERS,
    )
    assert conversation.status_code == 200
    assert conversation.json()["conversation_id"] == "conversation-phase6"

    timeline = client.get(
        "/api/operations/shipments/AWB-PHASE6/timeline",
        headers=AUTH_HEADERS,
    )
    assert timeline.status_code == 200
    assert timeline.json()[0]["event_type"] == "conversation_started"

    metrics = client.get("/api/operations/metrics", headers=AUTH_HEADERS)
    assert metrics.status_code == 200
    assert "rescue_percentage" in metrics.json()


def test_human_takeover_resume_and_close() -> None:
    init_db()
    takeover = client.post(
        "/api/operations/conversations/conversation-phase6/takeover",
        params={
            "agent_name": "Operations Agent",
            "reason": "Address dispute",
        },
        headers=AUTH_HEADERS,
    )
    assert takeover.status_code == 200
    assert takeover.json()["human_takeover"] is True

    conversation = client.get(
        "/api/operations/shipments/AWB-PHASE6/conversation",
        headers=AUTH_HEADERS,
    )
    assert conversation.json()["human_takeover"] is True

    resume = client.post(
        "/api/operations/conversations/conversation-phase6/resume",
        headers=AUTH_HEADERS,
    )
    assert resume.status_code == 200
    assert resume.json()["human_takeover"] is False

    close = client.post(
        "/api/operations/conversations/conversation-phase6/close",
        headers=AUTH_HEADERS,
    )
    assert close.status_code == 200
    assert close.json()["status"] == "closed"
