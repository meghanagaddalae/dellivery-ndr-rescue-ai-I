"""Server-side client for authenticated operations API requests."""

from typing import Any
from urllib.parse import urlsplit

import httpx


class OperationsAPIError(Exception):
    """A safe, non-sensitive operations API request error."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OperationsAPIClient:
    """Send operations credentials from the Streamlit server only."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        parsed_url = urlsplit(self.base_url)
        if (
            parsed_url.scheme not in {"http", "https"}
            or not parsed_url.hostname
            or parsed_url.username
            or parsed_url.password
        ):
            raise ValueError("Operations API URL must be a valid HTTP(S) URL")
        if parsed_url.scheme != "https" and parsed_url.hostname not in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise ValueError("HTTPS is required for remote operations API connections")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    def get(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
    ) -> Any:
        return self._request("GET", path, params=params)

    def post(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
    ) -> Any:
        return self._request("POST", path, params=params)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
    ) -> Any:
        try:
            response = httpx.request(
                method,
                f"{self.base_url}/{path.lstrip('/')}",
                headers={"X-Operations-API-Key": self.api_key},
                params=params,
                timeout=self.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise OperationsAPIError("Operations service is unavailable") from exc

        if response.status_code == 401:
            raise OperationsAPIError(
                "Operations API authentication failed",
                status_code=401,
            )
        if not response.is_success:
            raise OperationsAPIError(
                "Operations API request failed",
                status_code=response.status_code,
            )

        try:
            return response.json()
        except ValueError as exc:
            raise OperationsAPIError(
                "Operations API returned an invalid response"
            ) from exc
