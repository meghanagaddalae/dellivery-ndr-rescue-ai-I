import pytest

from app.frontend.backend_url import validate_backend_url


@pytest.mark.parametrize(
    "backend_url",
    [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://[::1]:8000",
    ],
)
def test_backend_url_allows_http_for_explicit_local_hosts(
    backend_url: str,
) -> None:
    assert validate_backend_url(backend_url) == backend_url


def test_backend_url_allows_https_for_remote_hosts() -> None:
    assert (
        validate_backend_url("https://api.example.test/")
        == "https://api.example.test"
    )


@pytest.mark.parametrize(
    "backend_url",
    [
        "http://api.example.test",
        "http://localhost.example.test",
        "http://127.0.0.2",
        "http://localhost:invalid",
        "https://api.example.test:",
        "http://user:password@localhost:8000",
        "https://api.example.test/path?query=key",
        "https://api.example.test/#fragment",
        "https://api.example.test\\@evil.test",
        "",
    ],
)
def test_backend_url_rejects_remote_http_and_malformed_urls(
    backend_url: str,
) -> None:
    with pytest.raises(ValueError):
        validate_backend_url(backend_url)
