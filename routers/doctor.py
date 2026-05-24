from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select

from config import get_settings
from dependencies import CurrentUser, DbSession, require_role
from models import DoctorPatientAssignment, DoctorReview, Medication, RiskAssessment, SafetySignal, User
from response_utils import serialize_adherence_log, serialize_medication, serialize_risk_assessment, serialize_user, utc_iso
from schemas.doctor import DoctorConnectCreate
from schemas.doctor_review import DoctorReviewCreate
from services.adherence_service import compute_adherence_rate, get_recent_history
from services.analytics_service import get_last_taken_at, get_latest_risk_assessment, get_patient_dashboard, risk_level_sort_value
from services.clinical_insight_service import build_soap_note
from services.doctor_review_service import count_pending_signals, create_review, get_doctor_reviews, get_pending_signals, get_reviews_for_signal
from services.escalation_timeout_service import check_escalation_timeouts


router = APIRouter(prefix="/doctor", tags=["Doctor"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


def _supervisor_mode() -> bool:
    """Demo flag: doctor acts as DOTS regional supervisor and sees all patients."""
    return get_settings().demo_doctor_sees_all_patients


def _get_assignment(db: DbSession, doctor_id: int, patient_id: int) -> DoctorPatientAssignment | None:
    return db.scalar(
        select(DoctorPatientAssignment).where(
            DoctorPatientAssignment.doctor_id == doctor_id,
            DoctorPatientAssignment.patient_id == patient_id,
            DoctorPatientAssignment.is_active.is_(True),
        )
    )


def _can_view_patient(db: DbSession, doctor_id: int, patient_id: int) -> bool:
    if _supervisor_mode():
        return True
    return _get_assignment(db, doctor_id, patient_id) is not None


def _list_visible_patients(db: DbSession, doctor: User) -> list[User]:
    """Return patients visible to this doctor (assigned, plus all in supervisor mode)."""
    if _supervisor_mode():
        stmt = select(User).where(User.role == "patient").order_by(User.id.asc())
        return list(db.scalars(stmt).all())
    assignments = list(
        db.scalars(
            select(DoctorPatientAssignment).where(
                DoctorPatientAssignment.doctor_id == doctor.id,
                DoctorPatientAssignment.is_active.is_(True),
            )
        ).all()
    )
    patients: list[User] = []
    for assignment in assignments:
        patient = db.get(User, assignment.patient_id)
        if patient is not None:
            patients.append(patient)
    return patients


def _serialize_safety_signal(signal: SafetySignal) -> dict:
    try:
        related_data = json.loads(signal.related_data or "{}")
    except json.JSONDecodeError:
        related_data = {}
    return {
        "id": signal.id,
        "patient_id": signal.patient_id,
        "rule_code": signal.rule_code,
        "source": signal.source,
        "severity": signal.severity,
        "title": signal.title,
        "message": signal.message,
        "action": signal.action,
        "related_data": related_data,
        "status": signal.status,
        "doctor_review_status": getattr(signal, "doctor_review_status", "pending"),
        "created_at": utc_iso(signal.created_at),
        "updated_at": utc_iso(signal.updated_at),
    }


def _active_signal_summary(db: DbSession, patient_id: int) -> tuple[int, dict | None]:
    count = int(
        db.scalar(
            select(func.count())
            .select_from(SafetySignal)
            .where(SafetySignal.patient_id == patient_id, SafetySignal.status == "active")
        )
        or 0
    )
    latest = db.scalar(
        select(SafetySignal)
        .where(SafetySignal.patient_id == patient_id, SafetySignal.status == "active")
        .order_by(SafetySignal.updated_at.desc())
        .limit(1)
    )
    return count, _serialize_safety_signal(latest) if latest else None


def _visible_patient_ids(db: DbSession, doctor: User) -> list[int]:
    return [patient.id for patient in _list_visible_patients(db, doctor)]


def _count_pending_signals(db: DbSession, patient_ids: list[int]) -> int:
    return count_pending_signals(db, patient_ids)


@router.post("/connect", status_code=status.HTTP_201_CREATED)
def connect_doctor(payload: DoctorConnectCreate, db: DbSession, current_user: CurrentUser):
    """Connect a patient to a doctor by phone for demo/MVP workflows."""
    if current_user.role != "patient":
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Faqat bemor doctor connection yarata oladi")

    doctor = db.scalar(select(User).where(User.phone == payload.phone))
    if doctor is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "USER_NOT_FOUND", "Bu telefon bo'yicha foydalanuvchi topilmadi")
    if doctor.role != "doctor":
        raise _http_error(status.HTTP_400_BAD_REQUEST, "INVALID_DOCTOR", "Bu foydalanuvchi doctor emas")

    assignment = db.scalar(
        select(DoctorPatientAssignment).where(
            DoctorPatientAssignment.doctor_id == doctor.id,
            DoctorPatientAssignment.patient_id == current_user.id,
        )
    )
    if assignment is None:
        assignment = DoctorPatientAssignment(
            doctor_id=doctor.id,
            patient_id=current_user.id,
            is_active=True,
        )
        db.add(assignment)
    else:
        assignment.is_active = True
        db.add(assignment)

    db.commit()
    db.refresh(assignment)
    return {"data": {"id": assignment.id, "doctor": serialize_user(doctor)}}


@router.get("/my-doctors")
def my_doctors(db: DbSession, current_user=Depends(require_role("patient"))):
    """List doctors connected to the authenticated patient."""
    assignments = list(
        db.scalars(
            select(DoctorPatientAssignment).where(
                DoctorPatientAssignment.patient_id == current_user.id,
                DoctorPatientAssignment.is_active.is_(True),
            )
        ).all()
    )
    doctors = []
    for assignment in assignments:
        doctor = db.get(User, assignment.doctor_id)
        if doctor is not None:
            doctors.append({"assignment_id": assignment.id, "doctor": serialize_user(doctor)})
    return {"data": doctors}


@router.get("/patients")
def doctor_patients(db: DbSession, current_user=Depends(require_role("doctor"))):
    """List patients visible to the authenticated doctor (assigned + supervisor mode)."""
    visible_patients = _list_visible_patients(db, current_user)

    patients = []
    for patient in visible_patients:
        latest_risk = get_latest_risk_assessment(db, patient.id)
        active_signal_count, latest_signal = _active_signal_summary(db, patient.id)
        patients.append(
            {
                "patient": serialize_user(patient),
                "latest_risk_level": latest_risk.risk_level if latest_risk else "low",
                "latest_risk_score": float(latest_risk.risk_score) if latest_risk else 0.0,
                "adherence_rate_7d": compute_adherence_rate(db, patient.id, 7),
                "last_seen": utc_iso(get_last_taken_at(db, patient.id)),
                "active_safety_signals": active_signal_count,
                "latest_safety_signal": latest_signal,
                "supervisor_mode": _supervisor_mode() and _get_assignment(db, current_user.id, patient.id) is None,
            }
        )

    patients.sort(
        key=lambda item: (
            risk_level_sort_value(item["latest_risk_level"]),
            item["latest_risk_score"],
        ),
        reverse=True,
    )
    return {"data": patients}


@router.get("/safety-signals")
def doctor_safety_signals(
    db: DbSession,
    status_value: str = "active",
    limit: int = 50,
    current_user=Depends(require_role("doctor")),
):
    """Return doctor-visible safety signal inbox rows."""
    patient_ids = _visible_patient_ids(db, current_user)
    if not patient_ids:
        return {"data": []}
    clean_limit = max(1, min(limit, 100))
    signals = list(
        db.scalars(
            select(SafetySignal)
            .where(
                SafetySignal.patient_id.in_(patient_ids),
                SafetySignal.status == status_value,
            )
            .order_by(SafetySignal.updated_at.desc())
            .limit(clean_limit)
        ).all()
    )
    data = []
    for signal in signals:
        patient = db.get(User, signal.patient_id)
        if patient is None:
            continue
        data.append({"patient": serialize_user(patient), "signal": _serialize_safety_signal(signal)})
    return {"data": data}


@router.post("/safety-signals/{signal_id}/resolve")
def resolve_doctor_safety_signal(signal_id: int, db: DbSession, current_user=Depends(require_role("doctor"))):
    """Mark a doctor-visible safety signal as resolved."""
    signal = db.get(SafetySignal, signal_id)
    if signal is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "SIGNAL_NOT_FOUND", "Safety signal topilmadi")
    if not _can_view_patient(db, current_user.id, signal.patient_id):
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu signal sizga biriktirilmagan patientniki")
    signal.status = "resolved"
    signal.updated_at = datetime.now(timezone.utc)
    db.add(signal)
    db.commit()
    db.refresh(signal)
    patient = db.get(User, signal.patient_id)
    return {
        "data": {
            "patient": serialize_user(patient) if patient else None,
            "signal": _serialize_safety_signal(signal),
        }
    }


@router.get("/patient/{patient_id}")
def doctor_patient_detail(patient_id: int, db: DbSession, current_user=Depends(require_role("doctor"))):
    """Return a doctor-facing dashboard for a patient (assigned, or any patient in supervisor mode)."""
    if not _can_view_patient(db, current_user.id, patient_id):
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu patient sizga biriktirilmagan")

    patient = db.get(User, patient_id)
    if patient is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "PATIENT_NOT_FOUND", "Patient topilmadi")

    medications = list(
        db.scalars(
            select(Medication).where(Medication.patient_id == patient_id, Medication.is_active.is_(True))
        ).all()
    )
    risks = list(
        db.scalars(
            select(RiskAssessment).where(RiskAssessment.patient_id == patient_id).order_by(RiskAssessment.created_at.desc()).limit(30)
        ).all()
    )
    safety_signals = list(
        db.scalars(
            select(SafetySignal)
            .where(SafetySignal.patient_id == patient_id, SafetySignal.status == "active")
            .order_by(SafetySignal.updated_at.desc())
            .limit(20)
        ).all()
    )

    return {
        "data": {
            "patient": serialize_user(patient),
            "dashboard": get_patient_dashboard(db, patient_id),
            "medications": [serialize_medication(medication) for medication in medications],
            "recent_adherence_logs": [serialize_adherence_log(log) for log in get_recent_history(db, patient_id, 30)[:20]],
            "risk_timeline": [serialize_risk_assessment(risk) for risk in risks],
            "active_safety_signals": [_serialize_safety_signal(signal) for signal in safety_signals],
        }
    }


@router.get("/patient/{patient_id}/soap-note")
def doctor_patient_soap_note(patient_id: int, db: DbSession, current_user=Depends(require_role("doctor"))):
    """Generate a concise SOAP note from adherence, risk, side-effect, and chat signals."""
    if not _can_view_patient(db, current_user.id, patient_id):
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu patient sizga biriktirilmagan")
    patient = db.get(User, patient_id)
    if patient is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "PATIENT_NOT_FOUND", "Patient topilmadi")
    return {"data": build_soap_note(db, patient)}


@router.get("/high-risk-patients")
def doctor_high_risk_patients(db: DbSession, current_user=Depends(require_role("doctor"))):
    """List visible patients (assigned + supervisor) whose latest risk level is high or critical."""
    visible_patients = _list_visible_patients(db, current_user)
    data = []
    for patient in visible_patients:
        latest_risk = get_latest_risk_assessment(db, patient.id)
        if latest_risk is None or latest_risk.risk_level not in {"high", "critical"}:
            continue
        active_signal_count, latest_signal = _active_signal_summary(db, patient.id)
        data.append(
            {
                "patient": serialize_user(patient),
                "risk": serialize_risk_assessment(latest_risk),
                "adherence_rate_7d": compute_adherence_rate(db, patient.id, 7),
                "last_seen": utc_iso(get_last_taken_at(db, patient.id)),
                "active_safety_signals": active_signal_count,
                "latest_safety_signal": latest_signal,
                "supervisor_mode": _supervisor_mode() and _get_assignment(db, current_user.id, patient.id) is None,
            }
        )

    data.sort(
        key=lambda item: (
            risk_level_sort_value(item["risk"]["risk_level"]),
            item["risk"]["risk_score"],
        ),
        reverse=True,
    )
    return {"data": data}


# --- Doctor Review Workflow ---


def _serialize_review(review: DoctorReview) -> dict:
    return {
        "id": review.id,
        "signal_id": review.signal_id,
        "doctor_id": review.doctor_id,
        "action": review.action,
        "note": review.note,
        "modified_action": review.modified_action,
        "created_at": utc_iso(review.created_at),
    }


@router.get("/inbox")
def doctor_inbox(
    db: DbSession,
    limit: int = 20,
    offset: int = 0,
    current_user=Depends(require_role("doctor")),
):
    """Return pending safety signals awaiting doctor review (paginated)."""
    patient_ids = _visible_patient_ids(db, current_user)
    clean_limit = max(1, min(limit, 100))
    clean_offset = max(0, offset)
    signals = get_pending_signals(db, patient_ids, clean_limit, clean_offset)
    total = _count_pending_signals(db, patient_ids)
    data = []
    for signal in signals:
        patient = db.get(User, signal.patient_id)
        if patient is None:
            continue
        data.append({"patient": serialize_user(patient), "signal": _serialize_safety_signal(signal)})
    return {"data": data, "pagination": {"total": total, "limit": clean_limit, "offset": clean_offset}}


@router.post("/review/{signal_id}")
def doctor_review_signal(
    signal_id: int,
    payload: DoctorReviewCreate,
    db: DbSession,
    current_user=Depends(require_role("doctor")),
):
    """Doctor confirms/dismisses/modifies a safety signal."""
    signal = db.get(SafetySignal, signal_id)
    if signal is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "SIGNAL_NOT_FOUND", "Safety signal topilmadi")
    if not _can_view_patient(db, current_user.id, signal.patient_id):
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu signal sizga biriktirilmagan patientniki")

    try:
        review = create_review(
            db,
            signal=signal,
            doctor_id=current_user.id,
            action=payload.action.value,
            note=payload.note,
            modified_action=payload.modified_action,
        )
    except ValueError as exc:
        raise _http_error(status.HTTP_409_CONFLICT, "SIGNAL_ALREADY_RESOLVED", str(exc))
    patient = db.get(User, signal.patient_id)
    return {
        "data": {
            "review": _serialize_review(review),
            "signal": _serialize_safety_signal(signal),
            "patient": serialize_user(patient) if patient else None,
        }
    }


@router.get("/reviews")
def doctor_review_history(
    db: DbSession,
    limit: int = 50,
    current_user=Depends(require_role("doctor")),
):
    """Return the doctor's review history."""
    reviews = get_doctor_reviews(db, current_user.id, limit)
    data = []
    for review in reviews:
        signal = db.get(SafetySignal, review.signal_id)
        data.append({
            "review": _serialize_review(review),
            "signal": _serialize_safety_signal(signal) if signal else None,
        })
    return {"data": data}


@router.get("/reviews/{signal_id}")
def doctor_reviews_for_signal(
    signal_id: int,
    db: DbSession,
    current_user=Depends(require_role("doctor")),
):
    """Return review history for a specific safety signal."""
    signal = db.get(SafetySignal, signal_id)
    if signal is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "SIGNAL_NOT_FOUND", "Safety signal topilmadi")
    if not _can_view_patient(db, current_user.id, signal.patient_id):
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu signal sizga biriktirilmagan patientniki")
    reviews = get_reviews_for_signal(db, signal_id)
    return {"data": [_serialize_review(r) for r in reviews]}


@router.post("/escalation-check")
def run_escalation_check(db: DbSession, current_user=Depends(require_role("doctor"))):
    """Manually trigger escalation timeout check for overdue signals."""
    escalated = check_escalation_timeouts(db)
    return {"data": {"escalated_count": escalated}}
