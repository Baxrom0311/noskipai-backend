"""Escalation timeout: flag urgent signals unreviewed past threshold."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from models import Notification, User
from models.clinical import SafetySignal
from models.doctor_assignment import DoctorPatientAssignment

# Timeout thresholds by severity
_TIMEOUT_HOURS = {"critical": 2, "urgent": 6, "caution": 24}

_ESCALATION_MSG = {
    "uz": "⚠️ Signal {title} ({severity}) {hours} soat davomida ko'rib chiqilmadi. Tezkor amal kerak.",
    "ru": "⚠️ Сигнал {title} ({severity}) не рассмотрен {hours} ч. Требуется срочное действие.",
}


def check_escalation_timeouts(db: Session) -> int:
    """Find overdue signals and notify assigned doctors. Returns count of escalated signals."""
    now = datetime.now(timezone.utc)
    escalated = 0

    for severity, hours in _TIMEOUT_HOURS.items():
        cutoff = now - timedelta(hours=hours)
        overdue = list(
            db.scalars(
                select(SafetySignal).where(
                    SafetySignal.status == "active",
                    SafetySignal.severity == severity,
                    SafetySignal.created_at <= cutoff,
                )
            ).all()
        )
        for signal in overdue:
            signal.status = "escalated"
            signal.updated_at = now
            db.add(signal)
            _notify_doctors_escalation(db, signal, hours)
            escalated += 1

    if escalated:
        db.commit()
    return escalated


def _notify_doctors_escalation(db: Session, signal: SafetySignal, hours: int) -> None:
    assignments = db.scalars(
        select(DoctorPatientAssignment).where(
            DoctorPatientAssignment.patient_id == signal.patient_id,
            DoctorPatientAssignment.is_active.is_(True),
        )
    ).all()
    for assignment in assignments:
        doctor = db.get(User, assignment.doctor_id)
        if not doctor:
            continue
        lang = doctor.language if doctor.language in _ESCALATION_MSG else "uz"
        message = _ESCALATION_MSG[lang].format(title=signal.title, severity=signal.severity, hours=hours)
        db.add(Notification(user_id=doctor.id, type="escalation_timeout", channel="in_app", message=message))
        if doctor.telegram_id:
            db.add(Notification(user_id=doctor.id, type="escalation_timeout", channel="telegram", message=message))
