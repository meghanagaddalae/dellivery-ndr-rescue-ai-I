"""Authentication dependencies for internal operations APIs."""

import hmac

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader

from app.config import get_settings


operations_api_key_header = APIKeyHeader(
    name="X-Operations-API-Key",
    auto_error=False,
)


def require_operations_api_key(
    supplied_key: str | None = Depends(operations_api_key_header),
) -> None:
    configured_key = get_settings().operations_api_key
    if configured_key is None or supplied_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid operations credentials",
        )

    expected = configured_key.get_secret_value()
    if not expected.strip() or not hmac.compare_digest(
        supplied_key.encode("utf-8"),
        expected.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid operations credentials",
        )
