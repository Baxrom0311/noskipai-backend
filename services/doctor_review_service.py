from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import User
from models.clinical import SafetySignal
from models.doctor_review import DoctorReview
from services.patient_notification_service import notify_patient_on_review

_ACTION_TO_STATUS = {
    "confirm": "reviewed",
    "dismiss": "dismissed",
    "modify": "reviewed",
    "request_info": "pending_info",
}


def create_review(
    db: Session,
    *,
    signal: SafetySignal,
    doctor_id: int,
    action: str,
    note: str | None,
    modified_action: str | None,
) -> DoctorReview:
    if signal.status not in ("active", "pending_info"):
        raise ValueError("SIGNAL_ALREADY_RESOLVED")

    review = DoctorReview(
        signal_id=signal.id,
        doctor_id=doctor_id,
        action=action,
        note=note,
        modified_action=modified_action,
    )
    db.add(review)

    signal.status = _ACTION_TO_STATUS.get(action, "active")
    signal.doctor_review_status = {"confirm": "confirmed", "dismiss": "dismissed", "modify": "modified", "request_info": "pending"}.get(action, "pending")
    signal.updated_at = datetime.now(timezone.utc)
    db.add(signal)

    # Notify patient about doctor's action
    patient = db.get(User, signal.patient_id)
    if patient:
        notify_patient_on_review(db, patient=patient, signal=signal, review=review)

    db.commit()
    db.refresh(review)
    return review


def get_pending_signals(db: Session, patient_ids: list[int], limit: int = 50, offset: int = 0) -> list[SafetySignal]:
    if not patient_ids:
        return []
    return list(
        db.scalars(
            select(SafetySignal)
            .where(SafetySignal.patient_id.in_(patient_ids), SafetySignal.status.in_(("active", "pending_info")))
            .order_by(SafetySignal.updated_at.desc())
            .offset(max(0, offset))
            .limit(max(1, min(limit, 100)))
        ).all()
    )


def count_pending_signals(db: Session, patient_ids: list[int]) -> int:
    if not patient_ids:
        return 0
    from sqlalchemy import func
    return int(
        db.scalar(
            select(func.count())
            .select_from(SafetySignal)
            .where(SafetySignal.patient_id.in_(patient_ids), SafetySignal.status.in_(("active", "pending_info")))
        ) or 0
    )


def get_doctor_reviews(db: Session, doctor_id: int, limit: int = 50) -> list[DoctorReview]:
    return list(
        db.scalars(
            select(DoctorReview)
            .where(DoctorReview.doctor_id == doctor_id)
            .order_by(DoctorReview.created_at.desc())
            .limit(max(1, min(limit, 100)))
        ).all()
    )


def get_reviews_for_signal(db: Session, signal_id: int) -> list[DoctorReview]:
    return list(
        db.scalars(
            select(DoctorReview)
            .where(DoctorReview.signal_id == signal_id)
            .order_by(DoctorReview.created_at.desc())
        ).all()
    )
