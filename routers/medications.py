from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from dependencies import DbSession, require_role
from models import Medication
from response_utils import serialize_medication, utc_iso
from schemas.medication import MedicationCreate, MedicationUpdate
from services.adherence_service import get_user_timezone, get_window_doses
from services.medication_enrichment_service import apply_drug_snapshot, refresh_full_drug_knowledge
from services.patient_refresh_service import refresh_patient_decision_state
from services.side_effect_calendar_service import build_side_effect_calendar


router = APIRouter(prefix="/medications", tags=["Medications"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


def _get_owned_medication(db: DbSession, patient_id: int, medication_id: int) -> Medication:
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


def _predictive_alert(
    language: str,
    timezone_name: str | None,
    medication_name: str,
    scheduled_time: datetime,
    status_value: str,
    has_log: bool,
) -> dict:
    now = datetime.now(timezone.utc)
    normalized_scheduled = scheduled_time if scheduled_time.tzinfo else scheduled_time.replace(tzinfo=timezone.utc)
    minutes_since = int((now - normalized_scheduled.astimezone(timezone.utc)).total_seconds() // 60)
    if has_log and status_value not in {"missed", "skipped"}:
        return {"is_predictive_alert": False, "minutes_late": max(minutes_since, 0), "alert_message": None}
    if minutes_since < 5 and status_value not in {"missed", "skipped"}:
        return {"is_predictive_alert": False, "minutes_late": max(minutes_since, 0), "alert_message": None}

    local_time = normalized_scheduled.astimezone(get_user_timezone(timezone_name)).strftime("%H:%M")
    if status_value == "missed" or minutes_since >= 60:
        elapsed = max(minutes_since, 0)
        if minutes_since < 0:
            if language == "ru":
                message = f"{medication_name} на {local_time} отмечен как пропущенный. Если это ошибка, нажмите «Принял»."
            elif language == "en":
                message = f"{medication_name} for {local_time} is marked as missed. If this is wrong, tap “Took it”."
            else:
                message = f"{local_time} dagi {medication_name} o'tkazib yuborilgan deb turibdi. Agar ichgan bo'lsangiz “Ichdim”ni bosing."
        elif language == "ru":
            message = f"Обычно вы принимаете {medication_name} около {local_time}. Уже {elapsed} мин прошло, отметки пока нет."
        elif language == "en":
            message = f"You usually take {medication_name} around {local_time}. It has been {elapsed} min and no dose is logged yet."
        else:
            message = f"Siz odatda {local_time} da {medication_name} ichasiz. {elapsed} daqiqa o'tdi, hali ichilgan deb belgilanmadi."
    else:
        if language == "ru":
            message = f"{medication_name} для {local_time} ещё не отмечен. Если приняли, нажмите «Принял»."
        elif language == "en":
            message = f"{medication_name} for {local_time} is not logged yet. If you took it, tap “Took it”."
        else:
            message = f"{local_time} dagi {medication_name} hali ko'rinmadi. Ichgan bo'lsangiz “Ichdim”ni bosing."
    return {"is_predictive_alert": True, "minutes_late": max(minutes_since, 0), "alert_message": message}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_medication(payload: MedicationCreate, db: DbSession, current_user=Depends(require_role("patient"))):
    """Create a medication for the authenticated patient."""
    medication = Medication(
        patient_id=current_user.id,
        name=payload.name,
        dosage=payload.dosage,
        frequency=payload.frequency,
        times=json.dumps(payload.times),
        start_date=payload.start_date,
        end_date=payload.end_date,
        instructions=payload.instructions,
        disease=payload.disease,
    )
    apply_drug_snapshot(medication, language=current_user.language)
    db.add(medication)
    db.commit()
    db.refresh(medication)
    refresh_patient_decision_state(db, current_user)
    return {"data": serialize_medication(medication)}


@router.get("")
def list_medications(db: DbSession, current_user=Depends(require_role("patient"))):
    """List active medications for the authenticated patient."""
    stmt = (
        select(Medication)
        .where(Medication.patient_id == current_user.id, Medication.is_active.is_(True))
        .order_by(Medication.created_at.asc())
    )
    medications = list(db.scalars(stmt).all())
    return {"data": [serialize_medication(medication) for medication in medications]}


@router.get("/today")
def today_schedule(db: DbSession, current_user=Depends(require_role("patient"))):
    """Return the patient's local-day medication schedule with derived statuses."""
    doses = get_window_doses(db, current_user, 1)
    data = []
    for dose in doses:
        medication = dose["medication"]
        alert = _predictive_alert(
            current_user.language,
            current_user.timezone,
            medication.name,
            dose["scheduled_time"],
            dose["status"],
            dose.get("log") is not None,
        )
        data.append(
            {
                "medication_id": medication.id,
                "name": medication.name,
                "dosage": medication.dosage,
                "scheduled_time": utc_iso(dose["scheduled_time"]),
                "status": dose["status"],
                "instructions": medication.instructions,
                **alert,
            }
        )
    return {"data": data}


@router.get("/side-effect-calendar")
def side_effect_calendar(db: DbSession, current_user=Depends(require_role("patient"))):
    """Return a patient education calendar for expected TB medication side effects."""
    return {"data": build_side_effect_calendar(db, current_user)}


@router.get("/{medication_id}")
def get_medication(medication_id: int, db: DbSession, current_user=Depends(require_role("patient"))):
    """Get a single medication owned by the authenticated patient."""
    medication = _get_owned_medication(db, current_user.id, medication_id)
    return {"data": serialize_medication(medication)}


@router.post("/{medication_id}/drug-knowledge")
def refresh_medication_drug_knowledge(
    medication_id: int,
    db: DbSession,
    current_user=Depends(require_role("patient")),
):
    """Fetch official medication knowledge for one saved medication and persist the snapshot."""
    medication = _get_owned_medication(db, current_user.id, medication_id)
    knowledge = refresh_full_drug_knowledge(medication, language=current_user.language)
    db.add(medication)
    db.commit()
    db.refresh(medication)
    refresh_patient_decision_state(db, current_user)
    return {"data": knowledge}


@router.put("/{medication_id}")
def update_medication(
    medication_id: int,
    payload: MedicationUpdate,
    db: DbSession,
    current_user=Depends(require_role("patient")),
):
    """Update an existing medication owned by the authenticated patient."""
    medication = _get_owned_medication(db, current_user.id, medication_id)
    updates = payload.model_dump(exclude_unset=True)
    if "times" in updates:
        updates["times"] = json.dumps(updates["times"])
    for field, value in updates.items():
        setattr(medication, field, value)
    if {"name", "dosage", "times"} & set(updates):
        apply_drug_snapshot(medication, language=current_user.language)
    db.add(medication)
    db.commit()
    db.refresh(medication)
    refresh_patient_decision_state(db, current_user)
    return {"data": serialize_medication(medication)}


@router.delete("/{medication_id}")
def delete_medication(medication_id: int, db: DbSession, current_user=Depends(require_role("patient"))):
    """Soft-delete a medication by marking it inactive."""
    medication = _get_owned_medication(db, current_user.id, medication_id)
    medication.is_active = False
    db.add(medication)
    db.commit()
    refresh_patient_decision_state(db, current_user)
    return {"data": {"deleted": True, "id": medication_id}}
