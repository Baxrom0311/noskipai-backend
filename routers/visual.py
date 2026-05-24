from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from dependencies import DbSession, require_role
from models import Medication, PillAudit
from response_utils import serialize_adherence_log
from schemas.ai import VisualDotVerificationRequest
from schemas.pill_audit import PillAuditRequest
from services.adherence_service import ensure_utc, get_user_timezone, parse_medication_times, upsert_adherence_log, utc_now
from services.vision_service import get_vision_service
from utils.image import decode_image_payload as _decode_image_payload


router = APIRouter(tags=["Vision"])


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


def _expected_remaining(medication: Medication, timezone_name: str | None, starting_count: int) -> dict:
    patient_tz = get_user_timezone(timezone_name)
    local_today = utc_now().astimezone(patient_tz).date()
    effective_end = min(local_today, medication.end_date or local_today)
    treatment_days = max((effective_end - medication.start_date).days + 1, 0)
    doses_per_day = len(parse_medication_times(medication.times))
    expected_taken = min(treatment_days * doses_per_day, starting_count)
    return {
        "starting_count": starting_count,
        "treatment_days": treatment_days,
        "doses_per_day": doses_per_day,
        "expected_taken": expected_taken,
        "expected_remaining": max(starting_count - expected_taken, 0),
    }


def _audit_signal(visible_count: int | None, expected_remaining: int, confidence: int) -> dict:
    if visible_count is None or confidence < 45:
        return {
            "signal": "unknown",
            "difference": None,
            "risk_flag": False,
            "patient_message": "Tablet soni aniq ko'rinmadi. Yorug' joyda shishani qayta rasmga oling.",
        }
    difference = visible_count - expected_remaining
    if abs(difference) <= 1:
        return {"signal": "on_track", "difference": difference, "risk_flag": False, "patient_message": "Shisha auditi jadvalga mos ko'rinyapti."}
    if difference > 1:
        return {
            "signal": "possible_missed",
            "difference": difference,
            "risk_flag": True,
            "patient_message": f"Kutilgandan {difference} ta ko'proq tablet ko'rinyapti. Bu missed-dose ehtimolini bildiradi.",
        }
    return {
        "signal": "possible_extra_taken",
        "difference": difference,
        "risk_flag": True,
        "patient_message": f"Kutilgandan {abs(difference)} ta kam tablet ko'rinyapti. Doza chalkashuvi yoki ortiqcha qabul ehtimolini tekshiring.",
    }


@router.post("/medications/{medication_id}/pill-audit")
def pill_bottle_audit(
    medication_id: int,
    payload: PillAuditRequest,
    db: DbSession,
    current_user=Depends(require_role("patient")),
):
    medication = _get_owned_medication(db, current_user.id, medication_id)
    image_bytes = _decode_image_payload(payload.image_base64)
    expected = _expected_remaining(medication, current_user.timezone, payload.starting_count)
    vision = get_vision_service().count_pills(
        image_bytes=image_bytes,
        mime_type=payload.mime_type,
        medication_name=medication.name,
        dosage=medication.dosage,
        language=current_user.language,
    )
    confidence = int(vision.get("count_confidence") or 0)
    signal = _audit_signal(vision.get("visible_count"), expected["expected_remaining"], confidence)
    audit = PillAudit(
        medication_id=medication.id,
        patient_id=current_user.id,
        expected_count=expected["expected_remaining"],
        counted_count=vision.get("visible_count"),
        confidence=confidence,
        discrepancy=signal["difference"],
        signal=signal["signal"],
        raw_result=json.dumps({"expected": expected, "vision": vision, "signal": signal}, ensure_ascii=False),
    )
    db.add(audit)
    db.commit()
    db.refresh(audit)
    return {"data": {"audit_id": audit.id, "medication_id": medication.id, "medication_name": medication.name, **expected, **vision, **signal}}


@router.post("/adherence/visual-confirm")
def visual_confirm(
    payload: VisualDotVerificationRequest,
    db: DbSession,
    current_user=Depends(require_role("patient")),
):
    medication = None
    if payload.medication_id is not None:
        medication = _get_owned_medication(db, current_user.id, payload.medication_id)
    frames = [{"image_bytes": _decode_image_payload(frame.image_base64), "mime_type": frame.mime_type} for frame in payload.frames]
    result = get_vision_service().confirm_dot(
        frames=frames,
        medication_name=medication.name if medication else None,
        dosage=medication.dosage if medication else None,
        language=current_user.language,
    )
    adherence_log = None
    verified = (
        bool(result.get("ingestion_likely"))
        and bool(result.get("pill_visible"))
        and int(result.get("confidence") or 0) >= 70
        and payload.scheduled_time is not None
        and medication is not None
    )
    if verified:
        scheduled_time = ensure_utc(payload.scheduled_time)
        taken_at = datetime.now(timezone.utc)
        delay_minutes = max(int((taken_at - scheduled_time).total_seconds() // 60), 0)
        log = upsert_adherence_log(
            db,
            patient_id=current_user.id,
            medication_id=medication.id,
            scheduled_time=scheduled_time,
            taken_at=taken_at,
            status="taken" if delay_minutes <= 15 else "late",
            delay_minutes=delay_minutes,
            notes=f"visual_dot_verified confidence={result.get('confidence')}",
        )
        adherence_log = serialize_adherence_log(log)
    return {"data": {**result, "verified": verified, "marked_taken": adherence_log is not None, "adherence_log": adherence_log}}
