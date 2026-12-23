"""FastAPI application entry point."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.database import SessionLocal, init_db
from app.api import eval as eval_routes
from app.api import metrics as metrics_routes
from app.api import operations as operations_routes
from app.services.reminder_scheduler import ReminderScheduler
from app.services.reminder_service import InternalReminderDispatcher


settings = get_settings()


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Initialize application resources during startup."""

    init_db()
    dispatcher = InternalReminderDispatcher(
        SessionLocal,
        delay_seconds=settings.reminder_delay_seconds,
    )
    scheduler = ReminderScheduler(
        SessionLocal,
        dispatcher,
        poll_interval_seconds=settings.reminder_poll_interval_seconds,
    )
    if settings.reminder_delay_seconds > 0:
        await scheduler.start()
    application.state.reminder_scheduler = scheduler
    try:
        yield
    finally:
        await scheduler.stop()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    debug=settings.debug,
    lifespan=lifespan,
)

app.include_router(eval_routes.router)
app.include_router(metrics_routes.router)
app.include_router(operations_routes.router)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    """Return a non-sensitive service health response."""

    return {"status": "ok", "environment": settings.app_env}
