from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import ConversationState


STATE_TTL_HOURS = 6


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_active_conversation_state(db: Session, user_id: int) -> ConversationState | None:
    state = db.scalar(select(ConversationState).where(ConversationState.user_id == user_id))
    if state is None or state.status != "active":
        return None
    if _ensure_utc(state.expires_at) <= utc_now():
        state.status = "expired"
        db.add(state)
        db.commit()
        return None
    return state


def upsert_conversation_state(
    db: Session,
    *,
    user_id: int,
    intent: str,
    stage: str,
    slots: dict | None = None,
    last_question: str | None = None,
) -> ConversationState:
    state = db.scalar(select(ConversationState).where(ConversationState.user_id == user_id))
    if state is None:
        state = ConversationState(user_id=user_id, intent=intent, stage=stage, expires_at=_expiry())
        db.add(state)
    state.intent = intent
    state.stage = stage
    state.status = "active"
    state.slots_json = json.dumps(slots or {}, ensure_ascii=False)
    state.last_question = last_question
    state.expires_at = _expiry()
    state.updated_at = utc_now()
    db.commit()
    db.refresh(state)
    return state


def update_conversation_state(
    db: Session,
    state: ConversationState,
    *,
    stage: str | None = None,
    slots: dict | None = None,
    last_question: str | None = None,
    status: str | None = None,
) -> ConversationState:
    if stage is not None:
        state.stage = stage
    if slots is not None:
        state.slots_json = json.dumps(slots, ensure_ascii=False)
    if last_question is not None:
        state.last_question = last_question
    if status is not None:
        state.status = status
    state.expires_at = _expiry()
    state.updated_at = utc_now()
    db.add(state)
    db.commit()
    db.refresh(state)
    return state


def close_conversation_state(db: Session, state: ConversationState, status: str = "resolved") -> None:
    state.status = status
    state.updated_at = utc_now()
    db.add(state)
    db.commit()


def conversation_slots(state: ConversationState | None) -> dict:
    if state is None:
        return {}
    try:
        loaded = json.loads(state.slots_json or "{}")
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def serialize_conversation_state(state: ConversationState | None) -> dict | None:
    if state is None:
        return None
    return {
        "intent": state.intent,
        "stage": state.stage,
        "status": state.status,
        "slots": conversation_slots(state),
        "last_question": state.last_question,
        "expires_at": state.expires_at.isoformat(),
    }


def _expiry() -> datetime:
    return utc_now() + timedelta(hours=STATE_TTL_HOURS)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
