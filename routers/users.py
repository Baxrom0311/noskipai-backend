from __future__ import annotations

import json

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, status

from config import get_settings
from dependencies import CurrentUser, DbSession, require_internal_token
from models import Notification, User
from response_utils import serialize_user
from schemas.clinical_profile import ClinicalProfileUpdate
from schemas.user import InternalNotificationCreate, TelegramLinkConfirm, TelegramUpdate, UserUpdate
from services.clinical_profile_service import get_or_create_clinical_profile, serialize_clinical_profile, update_clinical_profile
from services.patient_refresh_service import refresh_patient_decision_state
from services.telegram_link_service import create_link_code, redeem_link_code


router = APIRouter(prefix="/users", tags=["Users"])
telegram_router = APIRouter(prefix="/telegram", tags=["Telegram Integration"])
internal_router = APIRouter(prefix="/internal", tags=["Internal"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


def _assign_telegram_id(db: DbSession, user: User, telegram_id: str) -> None:
    existing = db.query(User).filter(User.telegram_id == telegram_id, User.id != user.id).one_or_none()
    if existing is not None:
        existing.telegram_id = None
        db.add(existing)
    user.telegram_id = telegram_id
    db.add(user)


@router.get("/me")
def get_me(current_user: CurrentUser):
    """Return the authenticated user's profile."""
    return {"data": serialize_user(current_user)}


@router.put("/me")
def update_me(payload: UserUpdate, db: DbSession, current_user: CurrentUser):
    """Update basic profile information for the authenticated user."""
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(current_user, field, value)
    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return {"data": serialize_user(current_user)}


@router.get("/me/notifications")
def get_my_notifications(db: DbSession, current_user: CurrentUser, limit: int = 50, unread_only: bool = False):
    """Return notifications for the authenticated user."""
    from sqlalchemy import desc
    query = db.query(Notification).filter(Notification.user_id == current_user.id)
    if unread_only:
        query = query.filter(Notification.is_read == False)  # noqa: E712
    notifications = query.order_by(desc(Notification.sent_at)).limit(limit).all()
    unread_count = db.query(Notification).filter(Notification.user_id == current_user.id, Notification.is_read == False).count()  # noqa: E712
    return {"data": {"notifications": [_serialize_notification(n) for n in notifications], "unread_count": unread_count}}


@router.put("/me/notifications/{notification_id}/read")
def mark_notification_read(notification_id: int, db: DbSession, current_user: CurrentUser):
    """Mark a notification as read."""
    notif = db.query(Notification).filter(Notification.id == notification_id, Notification.user_id == current_user.id).first()
    if notif is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Bildirishnoma topilmadi")
    notif.is_read = True
    db.commit()
    return {"data": {"id": notif.id, "is_read": True}}


@router.put("/me/notifications/read-all")
def mark_all_notifications_read(db: DbSession, current_user: CurrentUser):
    """Mark all notifications as read."""
    db.query(Notification).filter(Notification.user_id == current_user.id, Notification.is_read == False).update({"is_read": True})  # noqa: E712
    db.commit()
    return {"data": {"status": "ok"}}


def _serialize_notification(n: Notification) -> dict:
    return {
        "id": n.id,
        "type": n.type,
        "channel": n.channel,
        "message": n.message,
        "related_data": json.loads(n.related_data) if n.related_data else None,
        "is_read": n.is_read,
        "sent_at": n.sent_at.isoformat() if n.sent_at else None,
    }


@router.get("/me/clinical-profile")
def get_my_clinical_profile(db: DbSession, current_user: CurrentUser):
    """Return patient clinical context used by medication safety analysis."""
    if current_user.role != "patient":
        raise _http_error(status.HTTP_403_FORBIDDEN, "PATIENT_ONLY", "Klinik profil faqat bemor uchun")
    profile = get_or_create_clinical_profile(db, current_user)
    return {"data": serialize_clinical_profile(profile)}


@router.put("/me/clinical-profile")
def update_my_clinical_profile(payload: ClinicalProfileUpdate, db: DbSession, current_user: CurrentUser):
    """Update patient clinical context for safer medication analysis."""
    if current_user.role != "patient":
        raise _http_error(status.HTTP_403_FORBIDDEN, "PATIENT_ONLY", "Klinik profil faqat bemor uchun")
    profile = update_clinical_profile(db, current_user, payload.model_dump(exclude_unset=True))
    refresh_patient_decision_state(db, current_user)
    return {"data": serialize_clinical_profile(profile)}


@router.post("/me/telegram")
def update_telegram(payload: TelegramUpdate, db: DbSession, current_user: CurrentUser):
    """Update the user's telegram_id manually."""
    _assign_telegram_id(db, current_user, payload.telegram_id)
    db.commit()
    db.refresh(current_user)
    return {"data": serialize_user(current_user)}


@router.post("/me/telegram-link-code")
def create_telegram_link_code(db: DbSession, current_user: CurrentUser):
    """Generate a one-time code used by the Telegram bot to link accounts."""
    return {"data": create_link_code(db, current_user.id)}


@telegram_router.post("/link/confirm", dependencies=[Depends(require_internal_token)])
def confirm_telegram_link(payload: TelegramLinkConfirm, db: DbSession):
    """Redeem a link code and attach a Telegram chat id to the target user."""
    user_id = redeem_link_code(db, payload.code)
    if user_id is None:
        raise _http_error(status.HTTP_400_BAD_REQUEST, "INVALID_LINK_CODE", "Link code topilmadi yoki eskirgan")

    user = db.get(User, user_id)
    if user is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "USER_NOT_FOUND", "Foydalanuvchi topilmadi")

    _assign_telegram_id(db, user, payload.telegram_id)
    db.commit()
    return {"data": {"linked": True, "user_id": user.id}}


@telegram_router.post("/webhook")
async def telegram_webhook(
    request: Request,
    payload: dict = Body(default_factory=dict),
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
):
    """Accept Telegram webhook payloads and forward them to the running bot worker when available."""
    settings = get_settings()
    if settings.telegram_webhook_secret and x_telegram_bot_api_secret_token != settings.telegram_webhook_secret:
        raise _http_error(status.HTTP_403_FORBIDDEN, "INVALID_TELEGRAM_SECRET", "Telegram webhook secret noto'g'ri")
    update_id = payload.get("update_id")
    service = getattr(request.app.state, "telegram_service", None)
    if service is not None:
        await service.process_update(payload)
    return {"data": {"received": True, "update_id": update_id}}


@internal_router.post(
    "/users/{user_id}/notify",
    dependencies=[Depends(require_internal_token)],
    status_code=status.HTTP_201_CREATED,
)
def create_notification(user_id: int, payload: InternalNotificationCreate, db: DbSession):
    """Persist a notification requested by an internal service such as the Telegram worker."""
    user = db.get(User, user_id)
    if user is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "USER_NOT_FOUND", "Foydalanuvchi topilmadi")

    notification = Notification(
        user_id=user_id,
        type=payload.type,
        channel=payload.channel,
        message=payload.message,
        related_data=json.dumps(payload.related_data) if payload.related_data is not None else None,
    )
    db.add(notification)
    db.commit()
    db.refresh(notification)
    return {"data": {"id": notification.id, "user_id": user_id}}
