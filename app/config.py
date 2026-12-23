"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_APP_SECRET_KEY = "change-this-secret-for-public-deployment"
load_dotenv(PROJECT_ROOT / ".env")


class Settings(BaseSettings):
    """Validated runtime settings."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Dellivery NDR Rescue AI"
    app_env: str = "development"
    debug: bool = False
    app_secret_key: str = PUBLIC_APP_SECRET_KEY
    database_url: str = f"sqlite:///{PROJECT_ROOT / 'app.db'}"
    eval_api_enabled: bool = False
    operations_api_key: SecretStr | None = None
    operations_api_url: str = "http://127.0.0.1:8000"

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str | None = None
    tms_timeout_seconds: float = Field(default=15.0, gt=0)
    tms_max_requests_per_minute: int = Field(default=30, gt=0)

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.0-flash"
    payment_link_allowed_hosts: list[str] = Field(default_factory=list)
    reminder_delay_seconds: int = Field(default=3600, ge=0)
    reminder_poll_interval_seconds: float = Field(default=30.0, gt=0)

    @model_validator(mode="after")
    def require_operations_key_in_production(self) -> "Settings":
        if self.app_env.casefold() in {"prod", "production"}:
            if (
                self.operations_api_key is None
                or not self.operations_api_key.get_secret_value().strip()
            ):
                raise ValueError(
                    "OPERATIONS_API_KEY must be configured in production"
                )
            if len(self.operations_api_key.get_secret_value()) < 32:
                raise ValueError(
                    "OPERATIONS_API_KEY must be at least 32 characters in production"
                )
            if (
                not self.app_secret_key.strip()
                or self.app_secret_key.strip().casefold()
                == PUBLIC_APP_SECRET_KEY.casefold()
            ):
                raise ValueError(
                    "APP_SECRET_KEY must be configured with a non-placeholder "
                    "value in production"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""

    return Settings()
