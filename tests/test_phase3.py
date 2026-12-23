"""Phase 3 TMS integration tests using mocked HTTP transports."""

import httpx
import pytest

import app.integrations.tms_client as tms_client_module
from app.integrations.tms_client import (
    TMSClient,
    TMSAuthenticationError,
    TMSNotFoundError,
    TMSWriteUncertainError,
)


@pytest.mark.asyncio
async def test_create_sandbox_tenant_uses_documented_contract() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/sandbox/tenants"
        assert request.headers["content-type"] == "application/json"
        assert "authorization" not in request.headers
        assert request.content == b'{"name":"Test Tenant"}'
        return httpx.Response(
            200,
            json={"api_key": "test-key", "tenant_id": "tenant-1"},
        )

    client = TMSClient(
        None,
        transport=httpx.MockTransport(handler),
        max_requests_per_minute=30,
    )

    result = await client.create_sandbox_tenant("Test Tenant")

    assert result["api_key"] == "test-key"


@pytest.mark.asyncio
async def test_ndr_pagination_uses_next_page() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.method == "GET"
        assert request.url.path == "/v1/ndr"
        assert request.headers["authorization"] == "Bearer test-key"

        if request.url.params["page"] == "1":
            return httpx.Response(
                200,
                json={"items": [{"awb": "AWB-1"}], "next_page": 2},
            )
        return httpx.Response(
            200,
            json={"items": [{"awb": "AWB-2"}], "next_page": None},
        )

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
    )

    events = [event async for event in client.iter_ndr_events(per_page=50)]

    assert [event["awb"] for event in events] == ["AWB-1", "AWB-2"]
    assert calls == 2


@pytest.mark.asyncio
async def test_get_pincode_uses_documented_endpoint_and_response_shape() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/pincodes/400013"
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(
            200,
            json={
                "pincode": "400013",
                "valid": True,
                "serviceable": True,
            },
        )

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
    )

    assert await client.get_pincode("400013") == {
        "pincode": "400013",
        "valid": True,
        "serviceable": True,
    }


@pytest.mark.asyncio
async def test_write_uses_idempotency_header_and_retries_500() -> None:
    write_attempts = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal write_attempts
        if request.url.path == "/v1/shipments/AWB-1/reattempt":
            write_attempts += 1
            assert request.headers["authorization"] == "Bearer test-key"
            assert request.headers["idempotency-key"] == "fixed-operation-key"
            assert request.content == (
                b'{"date":"2026-12-22","slot":"morning","note":"Customer confirmed"}'
            )
            if write_attempts == 1:
                return httpx.Response(500, json={"error": "flaky"})
            return httpx.Response(200, json={"status": "reattempt_scheduled"})
        if request.url.path == "/v1/shipments/AWB-1":
            return httpx.Response(
                200,
                json={"awb": "AWB-1", "status": "reattempt_scheduled"},
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
        max_retries=2,
    )

    result = await client.schedule_reattempt(
        "AWB-1",
        "2026-12-22",
        "morning",
        "Customer confirmed",
        idempotency_key="fixed-operation-key",
    )

    assert write_attempts == 2
    assert result["verified"] is True
    assert result["state"]["status"] == "reattempt_scheduled"


@pytest.mark.asyncio
async def test_uncertain_write_raises_when_state_not_verified() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rto"):
            return httpx.Response(500, json={"error": "lost response"})
        return httpx.Response(
            200,
            json={"awb": "AWB-2", "status": "ndr"},
        )

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )

    with pytest.raises(TMSWriteUncertainError):
        await client.confirm_rto(
            "AWB-2",
            reason="Customer refused",
            idempotency_key="rto-operation-key",
        )


@pytest.mark.asyncio
async def test_not_found_response_is_structured() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "Shipment not found"})

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(TMSNotFoundError) as exc:
        await client.get_shipment("UNKNOWN")

    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_rate_limiter_waits_for_sliding_window_expiry(monkeypatch) -> None:
    current_time = [100.0]
    requested_waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        requested_waits.append(seconds)
        current_time[0] += seconds

    monkeypatch.setattr(tms_client_module.time, "monotonic", lambda: current_time[0])
    monkeypatch.setattr(tms_client_module.asyncio, "sleep", fake_sleep)

    client = TMSClient("test-key", max_requests_per_minute=1)
    await client._wait_for_request_slot()

    current_time[0] += 59.5
    await client._wait_for_request_slot()

    assert requested_waits == [pytest.approx(0.5)]
    assert list(client._request_times) == [pytest.approx(160.0)]


@pytest.mark.asyncio
async def test_rate_limiter_admits_request_at_exact_window_boundary(
    monkeypatch,
) -> None:
    current_time = [10.0]
    requested_waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        requested_waits.append(seconds)
        current_time[0] += seconds

    monkeypatch.setattr(tms_client_module.time, "monotonic", lambda: current_time[0])
    monkeypatch.setattr(tms_client_module.asyncio, "sleep", fake_sleep)

    client = TMSClient("test-key", max_requests_per_minute=1)
    await client._wait_for_request_slot()

    current_time[0] += 60
    await client._wait_for_request_slot()

    assert requested_waits == []
    assert list(client._request_times) == [70.0]


@pytest.mark.asyncio
async def test_authentication_error_on_write_is_not_reported_as_uncertain() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(401, json={"error": "invalid key"})

    client = TMSClient(
        "invalid-key",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )

    with pytest.raises(TMSAuthenticationError):
        await client.confirm_rto(
            "AWB-AUTH",
            reason="Customer refused",
            idempotency_key="rto-auth-test",
        )

    assert calls == ["/v1/shipments/AWB-AUTH/rto"]


@pytest.mark.asyncio
async def test_authentication_error_during_verification_is_preserved() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/rto"):
            return httpx.Response(500, json={"error": "response lost"})
        return httpx.Response(401, json={"error": "invalid key"})

    client = TMSClient(
        "invalid-key",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )

    with pytest.raises(TMSAuthenticationError):
        await client.confirm_rto(
            "AWB-AUTH-VERIFY",
            reason="Customer refused",
            idempotency_key="rto-auth-verify-test",
        )

    assert calls == [
        "/v1/shipments/AWB-AUTH-VERIFY/rto",
        "/v1/shipments/AWB-AUTH-VERIFY",
    ]


@pytest.mark.asyncio
async def test_uncertain_write_is_accepted_when_state_verifies_success() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rto"):
            return httpx.Response(500, json={"error": "response lost"})
        return httpx.Response(
            200,
            json={"awb": "AWB-VERIFIED", "status": "rto"},
        )

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )

    result = await client.confirm_rto(
        "AWB-VERIFIED",
        reason="Customer refused",
        idempotency_key="rto-verified-test",
    )

    assert result["verified"] is True
    assert result["state"]["status"] == "rto"


@pytest.mark.asyncio
async def test_prepaid_pending_response_is_not_misreported_as_paid() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method + " " + request.url.path)
        if request.method == "POST":
            assert request.url.path == "/v1/shipments/AWB-PREPAID/payment-mode"
            assert request.content == b'{"mode":"prepaid"}'
            return httpx.Response(200, json={"status": "accepted"})
        return httpx.Response(200, json={"payment_mode": "PREPAID_PENDING"})

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
    )

    result = await client.set_payment_mode(
        "AWB-PREPAID",
        mode="prepaid",
        idempotency_key="prepaid-pending-test",
    )

    assert result["verified"] is True
    assert result["state"]["payment_mode"] == "PREPAID_PENDING"
    assert result["state"].get("paid") is not True
    assert calls == [
        "POST /v1/shipments/AWB-PREPAID/payment-mode",
        "GET /v1/shipments/AWB-PREPAID",
    ]


@pytest.mark.asyncio
async def test_lost_prepaid_response_reconciles_pending_payment_mode() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method + " " + request.url.path)
        if request.method == "POST":
            return httpx.Response(500, json={"error": "response lost"})
        return httpx.Response(
            200,
            json={
                "awb": "AWB-PREPAID-UNCERTAIN",
                "payment_mode": "PREPAID_PENDING",
                "timeline": [
                    {
                        "event_type": "PAYMENT_LINK_SENT",
                        "detail": "https://payments.example.test/pay/verified",
                    }
                ],
            },
        )

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )

    result = await client.set_payment_mode(
        "AWB-PREPAID-UNCERTAIN",
        mode="prepaid",
        idempotency_key="prepaid-pending-uncertain-test",
    )

    assert result["verified"] is True
    assert result["state"]["payment_mode"] == "PREPAID_PENDING"
    assert calls == [
        "POST /v1/shipments/AWB-PREPAID-UNCERTAIN/payment-mode",
        "GET /v1/shipments/AWB-PREPAID-UNCERTAIN",
    ]


@pytest.mark.asyncio
async def test_unexpected_nonempty_payment_response_is_not_verified() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method + " " + request.url.path)
        if request.method == "POST":
            return httpx.Response(200, json={"status": "accepted"})
        return httpx.Response(
            200,
            json={"awb": "AWB-PREPAID-UNVERIFIED", "payment_mode": "COD"},
        )

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )

    with pytest.raises(TMSWriteUncertainError):
        await client.set_payment_mode(
            "AWB-PREPAID-UNVERIFIED",
            mode="prepaid",
            idempotency_key="prepaid-unverified-test",
        )

    assert calls == [
        "POST /v1/shipments/AWB-PREPAID-UNVERIFIED/payment-mode",
        "GET /v1/shipments/AWB-PREPAID-UNVERIFIED",
    ]


@pytest.mark.parametrize(
    ("operation", "verified_state", "unverified_state", "path_suffix"),
    [
        (
            "reattempt",
            {"status": "reattempt_scheduled"},
            {"status": "ndr"},
            "reattempt",
        ),
        (
            "address",
            {
                "address": {
                    "line1": "42 Example Road",
                    "landmark": "Example Park",
                    "city": "Example City",
                    "pincode": "560001",
                }
            },
            {"address": {"line1": "Old Road"}},
            "address",
        ),
        ("rto", {"status": "rto"}, {"status": "ndr"}, "rto"),
        (
            "opt_out",
            {"customer_opted_out": True},
            {"customer_opted_out": False},
            "opt-out",
        ),
    ],
)
@pytest.mark.parametrize("state_matches", [True, False])
@pytest.mark.asyncio
async def test_write_requires_matching_readback(
    operation: str,
    verified_state: dict,
    unverified_state: dict,
    path_suffix: str,
    state_matches: bool,
) -> None:
    calls: list[str] = []
    idempotency_key = f"verified-{operation}-key"
    expected_state = verified_state if state_matches else unverified_state

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method + " " + request.url.path)
        if request.method == "POST":
            assert request.headers["idempotency-key"] == idempotency_key
            return httpx.Response(200, json={"status": "accepted"})
        return httpx.Response(200, json=expected_state)

    client = TMSClient(
        "test-key",
        transport=httpx.MockTransport(handler),
        max_retries=0,
    )

    async def write() -> dict:
        if operation == "reattempt":
            return await client.schedule_reattempt(
                "AWB-CONTRACT",
                "2026-12-23",
                "morning",
                "Customer confirmed",
                idempotency_key=idempotency_key,
            )
        if operation == "address":
            return await client.update_address(
                "AWB-CONTRACT",
                line1="42 Example Road",
                landmark="Example Park",
                city="Example City",
                pincode="560001",
                idempotency_key=idempotency_key,
            )
        if operation == "rto":
            return await client.confirm_rto(
                "AWB-CONTRACT",
                reason="Customer refused",
                idempotency_key=idempotency_key,
            )
        return await client.opt_out(
            "AWB-CONTRACT",
            idempotency_key=idempotency_key,
        )

    if state_matches:
        result = await write()
        assert result["verified"] is True
        assert result["state"] == verified_state
    else:
        with pytest.raises(TMSWriteUncertainError):
            await write()

    assert calls == [
        f"POST /v1/shipments/AWB-CONTRACT/{path_suffix}",
        "GET /v1/shipments/AWB-CONTRACT",
    ]
