"""Authentication and dashboard client regression tests."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

import app.api.auth as operations_auth
from app.config import Settings
from app.frontend.operations_api import OperationsAPIClient, OperationsAPIError
from app.main import app


TEST_OPERATIONS_API_KEY = "test-operations-api-key"
AUTH_HEADERS = {"X-Operations-API-Key": TEST_OPERATIONS_API_KEY}


@pytest.fixture
def configured_client(monkeypatch) -> TestClient:
    monkeypatch.setattr(
        operations_auth,
        "get_settings",
        lambda: SimpleNamespace(
            operations_api_key=SecretStr(TEST_OPERATIONS_API_KEY)
        ),
    )
    return TestClient(app)


@pytest.mark.parametrize(
    "path",
    [
        "/api/operations/metrics",
        "/api/operations/shipments",
        "/api/operations/shipments/not-a-real-shipment/conversation",
        "/api/operations/shipments/not-a-real-shipment/timeline",
    ],
)
def test_operations_reads_reject_missing_and_invalid_credentials(
    configured_client: TestClient,
    path: str,
) -> None:
    missing = configured_client.get(path)
    invalid = configured_client.get(
        path,
        headers={"X-Operations-API-Key": "wrong-key"},
    )
    valid = configured_client.get(
        path,
        headers=AUTH_HEADERS,
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert valid.status_code in {200, 404}
    assert TEST_OPERATIONS_API_KEY not in missing.text
    assert TEST_OPERATIONS_API_KEY not in invalid.text


@pytest.mark.parametrize(
    "path",
    [
        "/api/operations/conversations/not-a-real-conversation/takeover",
        "/api/operations/conversations/not-a-real-conversation/resume",
        "/api/operations/conversations/not-a-real-conversation/close",
    ],
)
def test_operations_mutations_reject_missing_and_invalid_credentials(
    configured_client: TestClient,
    path: str,
) -> None:
    missing = configured_client.post(path)
    invalid = configured_client.post(
        path,
        headers={"X-Operations-API-Key": "wrong-key"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401


def test_unconfigured_operations_key_fails_closed(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        operations_auth,
        "get_settings",
        lambda: SimpleNamespace(operations_api_key=None),
    )

    response = TestClient(app).get(
        "/api/operations/metrics",
        headers=AUTH_HEADERS,
    )

    assert response.status_code == 401


def test_production_settings_require_operations_key() -> None:
    with pytest.raises(ValidationError, match="OPERATIONS_API_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            operations_api_key=None,
            app_secret_key="production-encryption-key-for-tests",
        )
    with pytest.raises(ValidationError, match="at least 32 characters"):
        Settings(
            _env_file=None,
            app_env="production",
            operations_api_key=SecretStr("short"),
            app_secret_key="production-encryption-key-for-tests",
        )


def test_production_settings_reject_missing_app_secret_key(
    monkeypatch,
) -> None:
    monkeypatch.delenv("APP_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError, match="APP_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            operations_api_key=SecretStr(TEST_OPERATIONS_API_KEY * 2),
        )


@pytest.mark.parametrize(
    "app_secret_key",
    ["", "   ", "change-this-secret-for-public-deployment"],
)
def test_production_settings_reject_blank_or_placeholder_app_secret_key(
    app_secret_key: str,
) -> None:
    with pytest.raises(ValidationError, match="APP_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            operations_api_key=SecretStr(TEST_OPERATIONS_API_KEY * 2),
            app_secret_key=app_secret_key,
        )


def test_production_settings_accept_valid_app_secret_key() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        operations_api_key=SecretStr(TEST_OPERATIONS_API_KEY * 2),
        app_secret_key="a-valid-existing-production-encryption-key",
    )

    assert settings.app_secret_key == "a-valid-existing-production-encryption-key"


def test_development_settings_keep_the_existing_secret_default(
    monkeypatch,
) -> None:
    monkeypatch.delenv("APP_SECRET_KEY", raising=False)

    settings = Settings(_env_file=None, app_env="development")

    assert settings.app_secret_key == "change-this-secret-for-public-deployment"


def test_payment_link_hosts_load_from_environment(monkeypatch) -> None:
    monkeypatch.setenv(
        "PAYMENT_LINK_ALLOWED_HOSTS",
        '["payments.example.test"]',
    )

    settings = Settings(_env_file=None, app_env="development")

    assert settings.payment_link_allowed_hosts == ["payments.example.test"]


def test_dashboard_api_client_sends_server_configured_key(monkeypatch) -> None:
    import app.frontend.operations_api as operations_api_module

    calls = []

    class FakeResponse:
        status_code = 200
        is_success = True

        @staticmethod
        def json() -> dict[str, bool]:
            return {"ok": True}

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return FakeResponse()

    monkeypatch.setattr(operations_api_module.httpx, "request", fake_request)
    settings = Settings(
        _env_file=None,
        operations_api_key=SecretStr(TEST_OPERATIONS_API_KEY),
        operations_api_url="https://operations.internal:8000",
    )
    client = OperationsAPIClient(
        settings.operations_api_url,
        settings.operations_api_key.get_secret_value(),
    )

    assert client.get("/api/operations/metrics") == {"ok": True}
    assert calls[0][0:2] == (
        "GET",
        "https://operations.internal:8000/api/operations/metrics",
    )
    assert calls[0][2]["headers"] == AUTH_HEADERS
    assert TEST_OPERATIONS_API_KEY not in calls[0][1]


def test_dashboard_api_client_errors_do_not_expose_key(monkeypatch) -> None:
    import app.frontend.operations_api as operations_api_module

    class UnauthorizedResponse:
        status_code = 401
        is_success = False

    monkeypatch.setattr(
        operations_api_module.httpx,
        "request",
        lambda *args, **kwargs: UnauthorizedResponse(),
    )
    client = OperationsAPIClient(
        "https://operations.internal",
        TEST_OPERATIONS_API_KEY,
    )

    with pytest.raises(OperationsAPIError) as error:
        client.get("/api/operations/metrics")

    assert "authentication failed" in str(error.value)
    assert TEST_OPERATIONS_API_KEY not in str(error.value)


def test_dashboard_api_client_requires_https_for_remote_hosts() -> None:
    with pytest.raises(ValueError, match="HTTPS is required"):
        OperationsAPIClient(
            "http://operations.internal:8000",
            TEST_OPERATIONS_API_KEY,
        )
