from __future__ import annotations

import secrets
import string
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import TelegramLinkCode
from services.adherence_service import utc_now


def cleanup_link_codes(db: Session) -> None:
    now = utc_now()
    expired = list(
        db.scalars(
            select(TelegramLinkCode).where(TelegramLinkCode.expires_at <= now)
        ).all()
    )
    for item in expired:
        db.delete(item)
    if expired:
        db.flush()


def create_link_code(db: Session, user_id: int, expires_in_seconds: int = 300) -> dict[str, int | str]:
    cleanup_link_codes(db)

    existing_codes = list(
        db.scalars(
            select(TelegramLinkCode).where(TelegramLinkCode.user_id == user_id)
        ).all()
    )
    for item in existing_codes:
        db.delete(item)
    if existing_codes:
        db.flush()

    alphabet = string.ascii_uppercase + string.digits
    code = ""
    while True:
        candidate = "".join(secrets.choice(alphabet) for _ in range(6))
        exists = db.scalar(select(TelegramLinkCode.id).where(TelegramLinkCode.code == candidate))
        if exists is None:
            code = candidate
            break

    db.add(
        TelegramLinkCode(
            user_id=user_id,
            code=code,
            expires_at=utc_now() + timedelta(seconds=expires_in_seconds),
        )
    )
    db.commit()
    return {"code": code, "expires_in": expires_in_seconds}


def redeem_link_code(db: Session, code: str) -> int | None:
    cleanup_link_codes(db)
    item = db.scalar(
        select(TelegramLinkCode).where(TelegramLinkCode.code == code.upper())
    )
    if item is None:
        return None
    user_id = item.user_id
    db.delete(item)
    db.flush()
    return int(user_id)
