"""Validation for backend URLs that may receive sensitive request data."""

from urllib.parse import urlsplit


LOCAL_HTTP_HOSTS = {"localhost", "127.0.0.1", "::1"}


def validate_backend_url(backend_url: str) -> str:
    """Return a normalized safe backend URL or raise ValueError."""
    if not isinstance(backend_url, str) or not backend_url.strip():
        raise ValueError("Backend URL must be a valid HTTP(S) URL")

    normalized_url = backend_url.strip().rstrip("/")
    try:
        parsed_url = urlsplit(normalized_url)
        port = parsed_url.port
    except ValueError as exc:
        raise ValueError("Backend URL must be a valid HTTP(S) URL") from exc

    hostname = parsed_url.hostname
    if (
        parsed_url.scheme.casefold() not in {"http", "https"}
        or not hostname
        or parsed_url.username
        or parsed_url.password
        or parsed_url.query
        or parsed_url.fragment
        or "\\" in normalized_url
        or any(character.isspace() for character in normalized_url)
        or parsed_url.netloc.endswith(":")
        or port == 0
    ):
        raise ValueError("Backend URL must be a valid HTTP(S) URL")

    if (
        parsed_url.scheme.casefold() == "http"
        and hostname.casefold() not in LOCAL_HTTP_HOSTS
    ):
        raise ValueError("HTTPS is required for remote backend connections")

    return normalized_url
