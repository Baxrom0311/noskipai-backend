from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from models import AdherenceLog, FamilyObservation
from services.adherence_service import utc_now


def record_observation(
    db,
    *,
    family_member_id: int,
    patient_id: int,
    mood_signal: str,
    took_medication: bool,
    notes: str | None = None,
    observed_date: date | None = None,
) -> FamilyObservation:
    target_date = observed_date or utc_now().date()
    observation = db.scalar(
        select(FamilyObservation).where(
            FamilyObservation.family_member_id == family_member_id,
            FamilyObservation.patient_id == patient_id,
            FamilyObservation.date == target_date,
        )
    )
    if observation is None:
        observation = FamilyObservation(
            family_member_id=family_member_id,
            patient_id=patient_id,
            date=target_date,
            mood_signal=mood_signal,
            took_medication=took_medication,
            notes=notes,
        )
    else:
        observation.mood_signal = mood_signal
        observation.took_medication = took_medication
        observation.notes = notes
    db.add(observation)
    db.commit()
    db.refresh(observation)
    return observation


def detect_signal_mismatch(db, patient_id: int, target_date: date | None = None) -> dict:
    observed_date = target_date or utc_now().date()
    observations = list(
        db.scalars(
            select(FamilyObservation)
            .where(FamilyObservation.patient_id == patient_id, FamilyObservation.date == observed_date)
            .order_by(FamilyObservation.created_at.desc())
        ).all()
    )
    start = datetime.combine(observed_date, time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    logs = list(
        db.scalars(
            select(AdherenceLog).where(
                AdherenceLog.patient_id == patient_id,
                AdherenceLog.scheduled_time >= start,
                AdherenceLog.scheduled_time < end,
            )
        ).all()
    )
    patient_taken = any(log.status in {"taken", "late"} for log in logs)
    patient_missed = any(log.status in {"missed", "skipped"} for log in logs)
    family_concern = any(item.mood_signal in {"tired", "bad"} for item in observations)
    family_says_not_taken = any(not item.took_medication for item in observations)
    signals: list[str] = []
    if family_concern:
        signals.append("family_mood_concern")
    if family_says_not_taken and patient_taken:
        signals.append("self_report_family_mismatch")
    if family_says_not_taken and patient_missed:
        signals.append("missed_confirmed_by_family")
    return {
        "date": observed_date.isoformat(),
        "has_mismatch": bool(signals),
        "signals": signals,
        "family_observation_count": len(observations),
        "patient_taken_logged": patient_taken,
        "patient_missed_logged": patient_missed,
        "message": _mismatch_message(signals),
    }


def serialize_observation(observation: FamilyObservation) -> dict:
    return {
        "id": observation.id,
        "family_member_id": observation.family_member_id,
        "patient_id": observation.patient_id,
        "date": observation.date.isoformat(),
        "mood_signal": observation.mood_signal,
        "took_medication": observation.took_medication,
        "notes": observation.notes,
        "created_at": observation.created_at.isoformat().replace("+00:00", "Z"),
    }


def _mismatch_message(signals: list[str]) -> str:
    if "self_report_family_mismatch" in signals:
        return "Bemor logida doza ichilgan, lekin oila signali bunga mos kelmadi. Tekshirish kerak."
    if "missed_confirmed_by_family" in signals:
        return "Missed-dose oilaviy signal bilan ham tasdiqlandi."
    if "family_mood_concern" in signals:
        return "Oila bemorda charchoq/yomonlashish signalini bildirdi."
    return "Oilaviy signalda xavfli mismatch topilmadi."
