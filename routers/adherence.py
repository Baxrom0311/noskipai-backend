from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from dependencies import DbSession, require_role
from models import Medication
from response_utils import serialize_adherence_log
from schemas.adherence import AdherenceLogCreate, AdherenceMissedCreate
from services.adherence_service import (
    ensure_utc,
    get_recent_history,
    get_streak,
    get_window_doses,
    summarize_doses,
    upsert_adherence_log,
)
from services.patient_refresh_service import refresh_patient_decision_state


router = APIRouter(prefix="/adherence", tags=["Adherence"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


def _get_patient_medication(db: DbSession, patient_id: int, medication_id: int) -> Medication:
    medication = db.scalar(
        select(Medication).where(
            Medication.id == medication_id,
            Medication.patient_id == patient_id,
            Medication.is_active.is_(True),
        )
    )
    if medication is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "MEDICATION_NOT_FOUND", "Dori topilmadi")
    return medication


@router.post("/log", status_code=status.HTTP_201_CREATED)
def log_taken_dose(payload: AdherenceLogCreate, db: DbSession, current_user=Depends(require_role("patient"))):
    """Create or update an adherence log entry for a taken dose."""
    _get_patient_medication(db, current_user.id, payload.medication_id)
    scheduled_time = ensure_utc(payload.scheduled_time)
    taken_at = ensure_utc(payload.taken_at)
    delay_minutes = max(int((taken_at - scheduled_time).total_seconds() // 60), 0)
    status_value = "taken" if delay_minutes <= 15 else "late"
    log = upsert_adherence_log(
        db,
        patient_id=current_user.id,
        medication_id=payload.medication_id,
        scheduled_time=scheduled_time,
        taken_at=taken_at,
        status=status_value,
        delay_minutes=delay_minutes,
        mood=payload.mood,
        side_effects=payload.side_effects,
        notes=payload.notes,
    )
    refresh_patient_decision_state(db, current_user)
    return {"data": serialize_adherence_log(log)}


@router.post("/missed", status_code=status.HTTP_201_CREATED)
def mark_missed_dose(payload: AdherenceMissedCreate, db: DbSession, current_user=Depends(require_role("patient"))):
    """Create or update an adherence log entry for a missed dose."""
    _get_patient_medication(db, current_user.id, payload.medication_id)
    log = upsert_adherence_log(
        db,
        patient_id=current_user.id,
        medication_id=payload.medication_id,
        scheduled_time=ensure_utc(payload.scheduled_time),
        taken_at=None,
        status="missed",
        delay_minutes=0,
        notes=payload.notes,
    )
    refresh_patient_decision_state(db, current_user)
    return {"data": serialize_adherence_log(log)}


@router.get("/history")
def adherence_history(db: DbSession, days: int = 30, current_user=Depends(require_role("patient"))):
    """Return stored adherence logs for the authenticated patient."""
    logs = get_recent_history(db, current_user.id, days)
    return {"data": [serialize_adherence_log(log) for log in logs]}


@router.get("/stats")
def adherence_stats(db: DbSession, current_user=Depends(require_role("patient"))):
    """Return adherence metrics computed from the medication schedule and log overrides."""
    summary_7d = summarize_doses(get_window_doses(db, current_user, 7))
    summary_30d = summarize_doses(get_window_doses(db, current_user, 30))
    streak = get_streak(db, current_user.id)
    return {
        "data": {
            "adherence_rate_7d": summary_7d["adherence_rate"],
            "adherence_rate_30d": summary_30d["adherence_rate"],
            "total_doses": summary_30d["total_doses"],
            "taken": summary_30d["taken"],
            "missed": summary_30d["missed"],
            "late": summary_30d["late"],
            "current_streak": streak["current"],
            "longest_streak": streak["longest"],
            "by_medication": summary_30d["by_medication"],
        }
    }
