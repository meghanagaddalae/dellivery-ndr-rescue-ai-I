"""HTTP client for the Dellivery TMS sandbox."""

import asyncio
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx

from app.config import get_settings


class TMSError(Exception):
    """Base structured TMS integration error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.details = details or {}


class TMSAuthenticationError(TMSError):
    """The supplied or generated TMS API key was rejected."""


class TMSNotFoundError(TMSError):
    """The requested TMS resource does not exist."""


class TMSRateLimitError(TMSError):
    """The TMS endpoint rejected a request due to a rate limit."""


class TMSValidationError(TMSError):
    """The TMS endpoint rejected request validation."""


class TMSWriteUncertainError(TMSError):
    """A write response was lost and existing state could not confirm success."""


class TMSClient:
    """Rate-limited, retrying client for the documented sandbox API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        max_requests_per_minute: int | None = None,
        max_retries: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.tms_api_key
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.timeout_seconds = timeout_seconds or settings.tms_timeout_seconds
        self.max_requests_per_minute = (
            max_requests_per_minute or settings.tms_max_requests_per_minute
        )
        self.max_retries = max_retries
        self._request_times: deque[float] = deque()
        self._lock = asyncio.Lock()
        self._transport = transport

    async def _wait_for_request_slot(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                while self._request_times and now - self._request_times[0] >= 60:
                    self._request_times.popleft()

                if len(self._request_times) < self.max_requests_per_minute:
                    self._request_times.append(now)
                    return

                wait_seconds = max(
                    0.0,
                    60 - (now - self._request_times[0]),
                )

            await asyncio.sleep(wait_seconds)

    @staticmethod
    def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    return max(0.0, float(retry_after))
                except ValueError:
                    pass
        return min(8.0, 0.5 * (2 ** attempt))

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        include_auth: bool = True,
    ) -> httpx.Response:
        headers = {
            "Accept": "application/json",
        }
        if self.api_key and include_auth:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        async with httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout_seconds,
            transport=self._transport,
        ) as client:
            for attempt in range(self.max_retries + 1):
                await self._wait_for_request_slot()
                try:
                    response = await client.request(
                        method,
                        path,
                        headers=headers,
                        json=json,
                        params=params,
                    )
                except httpx.TimeoutException as exc:
                    if attempt == self.max_retries:
                        raise TMSError("TMS request timed out") from exc
                    await asyncio.sleep(self._retry_delay(None, attempt))
                    continue
                except httpx.TransportError as exc:
                    if attempt == self.max_retries:
                        raise TMSError("TMS transport request failed") from exc
                    await asyncio.sleep(self._retry_delay(None, attempt))
                    continue

                if response.status_code in (429, 500, 502, 503, 504):
                    if attempt == self.max_retries:
                        if response.status_code == 429:
                            raise TMSRateLimitError(
                                "TMS rate limit exceeded",
                                status_code=response.status_code,
                                details=self._response_details(response),
                            )
                        raise TMSError(
                            f"TMS request failed with HTTP {response.status_code}",
                            status_code=response.status_code,
                            details=self._response_details(response),
                        )
                    await asyncio.sleep(
                        self._retry_delay(response, attempt)
                    )
                    continue

                self._raise_for_tms_error(response)
                return response

        raise TMSError("TMS request exhausted retries")

    @staticmethod
    def _response_details(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                return payload
        except (TypeError, ValueError):
            pass
        return {"body": response.text[:500]}

    def _raise_for_tms_error(self, response: httpx.Response) -> None:
        if response.is_success:
            return

        details = self._response_details(response)
        if response.status_code == 401:
            raise TMSAuthenticationError(
                "TMS authentication failed",
                status_code=401,
                details=details,
            )
        if response.status_code == 404:
            raise TMSNotFoundError(
                "TMS resource not found",
                status_code=404,
                details=details,
            )
        if response.status_code == 422:
            raise TMSValidationError(
                "TMS rejected invalid request data",
                status_code=422,
                details=details,
            )
        raise TMSError(
            f"TMS request failed with HTTP {response.status_code}",
            status_code=response.status_code,
            details=details,
        )

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise TMSError("TMS returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise TMSError("TMS returned an unexpected JSON structure")
        return payload

    async def create_sandbox_tenant(
        self,
        name: str,
    ) -> dict[str, Any]:
        """Create a sandbox tenant and receive its API key."""

        response = await self._request(
            "POST",
            "/v1/sandbox/tenants",
            json={"name": name},
            include_auth=False,
        )
        return self._json_object(response)

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        encoded_awb = quote(awb, safe="")
        response = await self._request(
            "GET",
            f"/v1/shipments/{encoded_awb}",
        )
        return self._json_object(response)

    async def get_ndr_events(
        self,
        *,
        status: str | None = None,
        awb: str | None = None,
        page: int = 1,
        per_page: int = 50,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "page": page,
            "per_page": per_page,
        }
        if status is not None:
            params["status"] = status
        if awb is not None:
            params["awb"] = awb

        response = await self._request(
            "GET",
            "/v1/ndr",
            params=params,
        )
        return self._json_object(response)

    async def iter_ndr_events(
        self,
        *,
        status: str | None = None,
        awb: str | None = None,
        per_page: int = 50,
    ):
        page = 1
        while True:
            payload = await self.get_ndr_events(
                status=status,
                awb=awb,
                page=page,
                per_page=per_page,
            )
            items = payload.get("items")
            if not isinstance(items, list):
                raise TMSError("TMS NDR page has no valid items list")

            for item in items:
                if isinstance(item, dict):
                    yield item

            next_page = payload.get("next_page")
            if next_page is None:
                break
            if not isinstance(next_page, int) or next_page <= page:
                raise TMSError("TMS returned an invalid pagination next_page")
            page = next_page

    async def get_pincode(self, pincode: str) -> dict[str, Any]:
        encoded_pincode = quote(pincode, safe="")
        response = await self._request(
            "GET",
            f"/v1/pincodes/{encoded_pincode}",
        )
        return self._json_object(response)

    async def schedule_reattempt(
        self,
        awb: str,
        date: str,
        slot: str,
        note: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        encoded_awb = quote(awb, safe="")
        return await self._verified_write(
            awb,
            action_type="reattempt",
            verifier=lambda: self.get_shipment(awb),
            expected_verifier=lambda shipment: (
                str(shipment.get("status", "")).lower()
                in {"reattempt_scheduled", "scheduled", "rescheduled"}
            ),
            idempotency_key=idempotency_key,
            request_callable=lambda key: self._request(
                "POST",
                f"/v1/shipments/{encoded_awb}/reattempt",
                json={"date": date, "slot": slot, "note": note},
                idempotency_key=key,
            ),
        )

    async def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        encoded_awb = quote(awb, safe="")
        return await self._verified_write(
            awb,
            action_type="address",
            verifier=lambda: self.get_shipment(awb),
            expected_verifier=lambda shipment: (
                shipment.get("address") == {
                    "line1": line1,
                    "landmark": landmark,
                    "city": city,
                    "pincode": pincode,
                }
            ),
            idempotency_key=idempotency_key,
            request_callable=lambda key: self._request(
                "POST",
                f"/v1/shipments/{encoded_awb}/address",
                json={
                    "line1": line1,
                    "landmark": landmark,
                    "city": city,
                    "pincode": pincode,
                },
                idempotency_key=key,
            ),
        )

    async def set_payment_mode(
        self,
        awb: str,
        *,
        mode: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        encoded_awb = quote(awb, safe="")
        return await self._verified_write(
            awb,
            action_type="payment-mode",
            verifier=lambda: self.get_shipment(awb),
            expected_verifier=lambda shipment: any(
                str(shipment.get(field, "")).strip().casefold()
                in {"prepaid", "prepaid_pending"}
                for field in ("payment_mode", "payment")
            ),
            idempotency_key=idempotency_key,
            request_callable=lambda key: self._request(
                "POST",
                f"/v1/shipments/{encoded_awb}/payment-mode",
                json={"mode": mode},
                idempotency_key=key,
            ),
        )

    async def confirm_rto(
        self,
        awb: str,
        *,
        reason: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        encoded_awb = quote(awb, safe="")
        return await self._verified_write(
            awb,
            action_type="rto",
            verifier=lambda: self.get_shipment(awb),
            expected_verifier=lambda shipment: (
                str(shipment.get("status", "")).lower() == "rto"
            ),
            idempotency_key=idempotency_key,
            request_callable=lambda key: self._request(
                "POST",
                f"/v1/shipments/{encoded_awb}/rto",
                json={"reason": reason},
                idempotency_key=key,
            ),
        )

    async def opt_out(
        self,
        awb: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        encoded_awb = quote(awb, safe="")
        return await self._verified_write(
            awb,
            action_type="opt-out",
            verifier=lambda: self.get_shipment(awb),
            expected_verifier=lambda shipment: (
                shipment.get("customer_opted_out") is True
                or shipment.get("opted_out") is True
            ),
            idempotency_key=idempotency_key,
            request_callable=lambda key: self._request(
                "POST",
                f"/v1/shipments/{encoded_awb}/opt-out",
                json={},
                idempotency_key=key,
            ),
        )

    async def register_webhook(self, url: str) -> dict[str, Any]:
        response = await self._request(
            "POST",
            "/v1/webhooks",
            json={"url": url},
        )
        return self._json_object(response)

    async def create_test_ndr(
        self,
        *,
        reason_code: str,
        language: str,
        customer_name: str,
    ) -> dict[str, Any]:
        response = await self._request(
            "POST",
            "/v1/sandbox/ndr",
            json={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )
        return self._json_object(response)

    async def _verified_write(
        self,
        awb: str,
        *,
        action_type: str,
        verifier: Callable[[], Awaitable[dict[str, Any]]],
        expected_verifier: Callable[[dict[str, Any]], bool],
        idempotency_key: str | None,
        request_callable: Callable[
            [str],
            Awaitable[httpx.Response],
        ],
    ) -> dict[str, Any]:
        operation_key = idempotency_key or str(uuid.uuid4())
        try:
            response = await request_callable(operation_key)
            payload = self._json_object(response)
            if payload:
                return payload
        except TMSError as exc:
            if exc.status_code is not None and exc.status_code < 500:
                raise
        except httpx.HTTPError:
            pass

        try:
            current_state = await verifier()
        except (TMSAuthenticationError, TMSNotFoundError, TMSValidationError):
            raise
        except TMSError as exc:
            raise TMSWriteUncertainError(
                f"{action_type} response is uncertain and state could not be verified",
                status_code=exc.status_code,
                details=exc.details,
            ) from exc

        if expected_verifier(current_state):
            return {
                "verified": True,
                "action": action_type,
                "awb": awb,
                "state": current_state,
            }

        raise TMSWriteUncertainError(
            f"{action_type} response is uncertain and shipment state did not confirm it",
            details={"current_shipment": current_state},
        )
