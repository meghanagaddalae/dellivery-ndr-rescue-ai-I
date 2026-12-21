"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parent.parent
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
    app_secret_key: str = "change-this-secret-for-public-deployment"
    database_url: str = f"sqlite:///{PROJECT_ROOT / 'app.db'}"
    eval_api_enabled: bool = False

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str | None = None
    tms_timeout_seconds: float = Field(default=15.0, gt=0)
    tms_max_requests_per_minute: int = Field(default=30, gt=0)

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.0-flash"
    reminder_delay_seconds: int = Field(default=3600, ge=0)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""

    return Settings()
