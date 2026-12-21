"""SQLite database engine, sessions and table initialization."""

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base class for SQLAlchemy models."""


settings = get_settings()
engine_options: dict[str, object] = {"pool_pre_ping": True}

if settings.database_url.startswith("sqlite"):
    engine_options["connect_args"] = {"check_same_thread": False}

engine = create_engine(settings.database_url, **engine_options)
SessionLocal = sessionmaker(
    bind=engine,
    class_=Session,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Provide one database session for a request."""

    with SessionLocal() as session:
        yield session


def init_db() -> None:
    """Create all registered tables that do not already exist."""

    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)

    if settings.database_url.startswith("sqlite"):
        with engine.begin() as connection:
            existing_columns = {
                row[1]
                for row in connection.exec_driver_sql(
                    "PRAGMA table_info(conversations)"
                )
            }
            for column_name, column_type in (
                ("state_data", "TEXT"),
                ("tms_api_key_encrypted", "TEXT"),
            ):
                if column_name not in existing_columns:
                    connection.exec_driver_sql(
                        f"ALTER TABLE conversations "
                        f"ADD COLUMN {column_name} {column_type}"
                    )
