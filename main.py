import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import inspect, text

import models  # noqa: F401
from config import get_settings
from database import Base, SessionLocal, engine
from routers import adherence, ai, analytics, auth, clinical, doctor, family, medications, risk, users, visual
from services.medication_enrichment_service import backfill_missing_drug_snapshots
from services.reminder_service import ReminderService
from services.telegram_service import TelegramService


settings = get_settings()
logger = logging.getLogger(__name__)
WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"


def _ensure_runtime_schema() -> None:
    """Keep the demo SQLite DB compatible without adding a full migration stack."""
    inspector = inspect(engine)
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "privacy_mode" not in user_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE users ADD COLUMN privacy_mode BOOLEAN NOT NULL DEFAULT 0"))
    medication_columns = {column["name"] for column in inspector.get_columns("medications")}
    medication_additions = {
        "rxcui": "VARCHAR(64)",
        "rxnorm_name": "VARCHAR(255)",
        "active_ingredients": "TEXT",
        "drug_source": "VARCHAR(255)",
        "drug_knowledge_snapshot": "TEXT",
        "knowledge_checked_at": "DATETIME",
    }
    missing_medication_columns = [
        (name, ddl_type)
        for name, ddl_type in medication_additions.items()
        if name not in medication_columns
    ]
    if missing_medication_columns:
        with engine.begin() as connection:
            for name, ddl_type in missing_medication_columns:
                connection.execute(text(f"ALTER TABLE medications ADD COLUMN {name} {ddl_type}"))
    # Add doctor_review_status to safety_signals if missing
    if inspector.has_table("safety_signals"):
        signal_columns = {column["name"] for column in inspector.get_columns("safety_signals")}
        if "doctor_review_status" not in signal_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE safety_signals ADD COLUMN doctor_review_status VARCHAR(30) NOT NULL DEFAULT 'pending'"))


INSECURE_SECRETS = {"change-this-in-production-please", "secret", "changeme", ""}


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Modern lifespan handler replacing deprecated on_event callbacks."""
    # --- startup ---
    if settings.jwt_secret in INSECURE_SECRETS:
        import os
        if os.environ.get("NOSKIPAI_ENV", "").lower() == "production":
            raise RuntimeError(
                "FATAL: JWT_SECRET is insecure. Set a strong JWT_SECRET before running in production."
            )
        logger.warning(
            "⚠️  JWT_SECRET is set to an insecure default. "
            "Set a strong JWT_SECRET in .env before deploying to production."
        )
    Base.metadata.create_all(bind=engine)
    _ensure_runtime_schema()
    with SessionLocal() as db:
        try:
            backfilled = backfill_missing_drug_snapshots(db, limit=25)
            if backfilled:
                logger.info("Backfilled drug snapshots for %s medications", backfilled)
        except Exception:
            logger.exception("Drug snapshot backfill failed; continuing startup")
    application.state.telegram_service = None
    application.state.reminder_service = None
    if settings.run_embedded_telegram_worker and settings.telegram_bot_token and settings.telegram_bot_token != "your-token-here":
        try:
            telegram_service = TelegramService(settings.telegram_bot_token)
            reminder_service = ReminderService(telegram_service)
            telegram_service.attach_reminder_service(reminder_service)
            await telegram_service.start()
            reminder_service.start()
            application.state.telegram_service = telegram_service
            application.state.reminder_service = reminder_service
        except Exception:
            logger.exception("Telegram worker failed to start; continuing without it")
    else:
        logger.info("Embedded Telegram worker not started")

    yield

    # --- shutdown ---
    reminder_service = getattr(application.state, "reminder_service", None)
    if reminder_service is not None:
        reminder_service.stop()
    telegram_service = getattr(application.state, "telegram_service", None)
    if telegram_service is not None:
        await telegram_service.stop()


app = FastAPI(title="NoSkipAI API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _error_payload(code: str, message: str, details):
    return {"error": {"code": code, "message": message, "details": details or {}}}


@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    code = detail.get("code", "HTTP_ERROR")
    message = detail.get("message", str(exc.detail))
    details = detail.get("details", {})
    return JSONResponse(status_code=exc.status_code, content=_error_payload(code, message, details))


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError):
    # Sanitize errors: ctx may contain non-serializable objects (e.g. ValueError instances)
    safe_errors = []
    for err in exc.errors():
        safe_err = {k: v for k, v in err.items() if k != "ctx"}
        if "ctx" in err:
            safe_err["ctx"] = {k: str(v) for k, v in err["ctx"].items()}
        safe_errors.append(safe_err)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=_error_payload("VALIDATION_ERROR", "So'rov formati noto'g'ri", {"errors": safe_errors}),
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception):
    logger.exception("Unhandled exception: %s", type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=_error_payload("INTERNAL_SERVER_ERROR", "Ichki server xatosi", {}),
    )


@app.get("/health")
def health():
    """Basic health check endpoint."""
    telegram_service = getattr(app.state, "telegram_service", None)
    return {
        "data": {
            "status": "ok",
            "gemini_enabled": bool(settings.gemini_api_key),
            "telegram_worker_enabled": bool(telegram_service and telegram_service.started),
        }
    }


@app.get("/public/app-config")
def public_app_config():
    telegram_service = getattr(app.state, "telegram_service", None)
    return {
        "data": {
            "app_name": "NoSkipAI",
            "gemini_enabled": bool(settings.gemini_api_key),
            "telegram_worker_enabled": bool(telegram_service and telegram_service.started),
            "telegram_bot_username": getattr(telegram_service, "bot_username", None),
            "visual_dot_enabled": True,
            "voice_chat_enabled": bool(settings.gemini_api_key),
            "family_observation_enabled": True,
        }
    }


@app.get("/", include_in_schema=False)
def landing_page():
    return FileResponse(WEBAPP_DIR / "index.html")


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(users.telegram_router)
app.include_router(users.internal_router)
app.include_router(medications.router)
app.include_router(adherence.router)
app.include_router(visual.router)
app.include_router(ai.router)
app.include_router(clinical.router)
app.include_router(risk.router)
app.include_router(family.router)
app.include_router(doctor.router)
app.include_router(analytics.router)
