"""Phase 5 exact evaluation API and write-back tests."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker

import app.api.eval as eval_routes
import app.main as main_module
import app.services.secret_service as secret_service
from app.main import app as fastapi_app
from app.database import Base, init_db, SessionLocal
from app.models.conversation import Conversation
from app.models.shipment import Shipment
from app.models.timeline import IdempotencyRecord
from app.services.secret_service import decrypt_secret, encrypt_secret
from app.services.tms_writeback_service import TMSWritebackService


class FakeTMSClient:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    async def get_ndr_events(self, **kwargs):
        return {
            "items": [{
                "awb": "AWB-EVAL-1",
                "reason_code": "CUSTOMER_UNREACHABLE",
                "language": "english",
            }],
            "next_page": None,
        }

    async def get_shipment(self, awb: str):
        return {"awb": awb, "status": "ndr"}


@pytest.fixture
def enabled_eval(monkeypatch):
    init_db()
    monkeypatch.setattr(
        eval_routes,
        "get_settings",
        lambda: SimpleNamespace(eval_api_enabled=True),
    )
    monkeypatch.setattr(eval_routes, "TMSClient", FakeTMSClient)


@pytest.fixture
def isolated_eval_db(monkeypatch, tmp_path):
    import app.models  # noqa: F401

    test_engine = create_engine(
        URL.create(
            "sqlite",
            database=str(tmp_path / "phase5_eval_test.db"),
        ),
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=test_engine)
    test_session_factory = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
    )

    def override_get_db():
        with test_session_factory() as session:
            yield session

    monkeypatch.setitem(
        fastapi_app.dependency_overrides,
        eval_routes.get_db,
        override_get_db,
    )
    monkeypatch.setattr(
        main_module,
        "init_db",
        lambda: Base.metadata.create_all(bind=test_engine),
    )
    monkeypatch.setattr(
        eval_routes,
        "get_settings",
        lambda: SimpleNamespace(eval_api_enabled=True),
    )
    monkeypatch.setattr(eval_routes, "TMSClient", FakeTMSClient)
    monkeypatch.setattr(
        secret_service,
        "get_settings",
        lambda: SimpleNamespace(app_secret_key="phase5-test-only-secret"),
    )

    yield test_session_factory
    test_engine.dispose()


def test_exact_start_conversation_contract(isolated_eval_db) -> None:
    with TestClient(fastapi_app) as client:
        response = client.post(
            "/api/eval/conversations",
            json={
                "awb": "AWB-EVAL-1",
                "tms_api_key": "sandbox-test-key",
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"conversation_id", "messages"}
    assert isinstance(body["conversation_id"], str)
    assert isinstance(body["messages"], list)
    assert set(body["messages"][0]) == {"text"}

    with isolated_eval_db() as session:
        conversation = session.get(Conversation, body["conversation_id"])
        assert conversation is not None
        assert conversation.awb == "AWB-EVAL-1"
        assert conversation.tms_api_key_encrypted
        assert decrypt_secret(conversation.tms_api_key_encrypted) == "sandbox-test-key"


def test_exact_message_contract_shape(enabled_eval, monkeypatch) -> None:
    init_db()
    with SessionLocal() as session:
        stale_shipment = session.get(Shipment, "AWB-MESSAGE-1")
        if stale_shipment is not None:
            session.delete(stale_shipment)
            session.commit()

        shipment = Shipment(
            awb="AWB-MESSAGE-1",
            current_status="ndr",
            language="english",
        )
        conversation = Conversation(
            id="message-contract-conversation",
            awb="AWB-MESSAGE-1",
            status="in_progress",
            language="english",
            reason_code="CUSTOMER_UNREACHABLE",
            state="collect_intent",
            tms_api_key_encrypted=encrypt_secret("sandbox-test-key"),
        )
        session.add(shipment)
        session.add(conversation)
        session.commit()

    async def fake_continue(self, **kwargs):
        return ["Please choose morning, afternoon or evening."]

    monkeypatch.setattr(
        "app.services.conversation_service.ConversationService.continue_conversation",
        fake_continue,
    )

    with TestClient(fastapi_app) as client:
        response = client.post(
            "/api/eval/conversations/message-contract-conversation/messages",
            json={"text": "Please re-attempt"},
        )

    assert response.status_code == 200
    assert set(response.json()) == {"messages"}
    assert set(response.json()["messages"][0]) == {"text"}


@pytest.mark.asyncio
async def test_writeback_reuses_completed_idempotency_record() -> None:
    init_db()
    with SessionLocal() as session:
        stale = session.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.operation_key.like(
                    "%idempotency-conversation:reattempt_scheduled%"
                )
            )
        ).scalars().all()
        for record in stale:
            session.delete(record)
        session.commit()

        conversation = Conversation(
            id="idempotency-conversation",
            awb="AWB-IDEMPOTENT",
            status="in_progress",
            language="english",
            reason_code="CUSTOMER_REFUSED",
            state="closed",
        )

        class FakeTMS:
            async def schedule_reattempt(self, *args, **kwargs):
                return {"status": "reattempt_scheduled"}

        service = TMSWritebackService(
            session,
            FakeTMS(),
            conversation.id,
        )
        first = await service.execute(
            awb="AWB-IDEMPOTENT",
            previous_state="ndr",
            outcome_type="reattempt_scheduled",
            outcome_data={"slot": "morning", "date": "2026-12-22"},
        )
        second = await service.execute(
            awb="AWB-IDEMPOTENT",
            previous_state="ndr",
            outcome_type="reattempt_scheduled",
            outcome_data={"slot": "morning", "date": "2026-12-22"},
        )

        assert first["deduplicated"] is False
        assert second["deduplicated"] is True
