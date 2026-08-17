import logging
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware

import models  # noqa: F401
from config import get_settings
from database import Base, engine
from services.reminder_service import ReminderService
from services.telegram_service import TelegramService


settings = get_settings()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI):
    Base.metadata.create_all(bind=engine)
    if settings.run_embedded_telegram_worker:
        logger.warning(
            "RUN_EMBEDDED_TELEGRAM_WORKER=true but task3_main.py is running as a standalone "
            "Telegram worker too. Do NOT run task3_main.py alongside main.py's embedded worker "
            "at the same time -- there is no cross-process lock, so both will poll Telegram "
            "simultaneously and cause duplicate reminders / duplicate auto-missed marks."
        )
    application.state.telegram_service = None
    application.state.reminder_service = None
    if settings.telegram_bot_token and settings.telegram_bot_token != "your-token-here":
        telegram_service = TelegramService(settings.telegram_bot_token)
        reminder_service = ReminderService(telegram_service)
        telegram_service.attach_reminder_service(reminder_service)
        await telegram_service.start()
        reminder_service.start()
        application.state.telegram_service = telegram_service
        application.state.reminder_service = reminder_service
        logger.info("Standalone Telegram service started")
    else:
        logger.info("Telegram bot token missing; standalone service started without bot")

    yield

    reminder_service = getattr(application.state, "reminder_service", None)
    if reminder_service is not None:
        reminder_service.stop()
    telegram_service = getattr(application.state, "telegram_service", None)
    if telegram_service is not None:
        await telegram_service.stop()


app = FastAPI(title="NoSkipAI Telegram Service", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {"data": {"status": "ok", "service": "telegram-worker"}}


@app.post("/telegram/webhook")
async def telegram_webhook(
    payload: dict = Body(default_factory=dict),
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
):
    if settings.telegram_webhook_secret and x_telegram_bot_api_secret_token != settings.telegram_webhook_secret:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "INVALID_TELEGRAM_SECRET", "message": "Telegram webhook secret noto'g'ri", "details": {}},
        )
    update_id = payload.get("update_id")
    telegram_service = getattr(app.state, "telegram_service", None)
    if telegram_service is not None:
        await telegram_service.process_update(payload)
    return {"data": {"received": True, "update_id": update_id}}
