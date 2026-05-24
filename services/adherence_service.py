from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from config import get_settings
from models import AdherenceLog, Medication, User


MISSED_GRACE_MINUTES = 60


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def get_user_timezone(timezone_name: str | None) -> ZoneInfo:
    settings = get_settings()
    target = timezone_name or settings.default_timezone
    try:
        return ZoneInfo(target)
    except ZoneInfoNotFoundError:
        return ZoneInfo(settings.default_timezone)


def parse_medication_times(raw_times: str | list[str]) -> list[str]:
    if isinstance(raw_times, list):
        return raw_times
    parsed = json.loads(raw_times)
    return [str(item) for item in parsed]


def schedule_key(medication_id: int, scheduled_time: datetime) -> str:
    return f"{medication_id}:{ensure_utc(scheduled_time).isoformat()}"


def get_local_date_range(patient: User, days: int, now: datetime | None = None) -> tuple[ZoneInfo, datetime, date, date]:
    current_utc = ensure_utc(now or utc_now())
    patient_tz = get_user_timezone(patient.timezone)
    local_now = current_utc.astimezone(patient_tz)
    end_date = local_now.date()
    start_date = end_date - timedelta(days=max(days - 1, 0))
    return patient_tz, local_now, start_date, end_date


def get_window_utc_bounds(patient: User, days: int, now: datetime | None = None) -> tuple[datetime, datetime]:
    patient_tz, _local_now, start_date, end_date = get_local_date_range(patient, days, now)
    start_utc = datetime.combine(start_date, time.min, tzinfo=patient_tz).astimezone(timezone.utc)
    end_utc = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=patient_tz).astimezone(timezone.utc)
    return start_utc, end_utc


def list_active_medications(db: Session, patient_id: int) -> list[Medication]:
    stmt = (
        select(Medication)
        .where(Medication.patient_id == patient_id, Medication.is_active.is_(True))
        .order_by(Medication.created_at.asc())
    )
    return list(db.scalars(stmt).all())


def build_expected_doses(
    medications: list[Medication],
    patient_timezone: ZoneInfo,
    start_date: date,
    end_date: date,
) -> list[dict]:
    doses: list[dict] = []
    for medication in medications:
        times = parse_medication_times(medication.times)
        current_date = max(start_date, medication.start_date)
        final_date = min(end_date, medication.end_date or end_date)
        while current_date <= final_date:
            for time_string in times:
                hours, minutes = map(int, time_string.split(":"))
                local_dt = datetime.combine(current_date, time(hours, minutes), tzinfo=patient_timezone)
                doses.append(
                    {
                        "medication": medication,
                        "scheduled_time": local_dt.astimezone(timezone.utc),
                        "local_date": current_date,
                    }
                )
            current_date += timedelta(days=1)
    doses.sort(key=lambda item: item["scheduled_time"])
    return doses


def get_logs_lookup(
    db: Session,
    patient_id: int,
    start_utc: datetime,
    end_utc: datetime,
) -> dict[str, AdherenceLog]:
    stmt = select(AdherenceLog).where(
        AdherenceLog.patient_id == patient_id,
        AdherenceLog.scheduled_time >= start_utc,
        AdherenceLog.scheduled_time < end_utc,
    )
    logs = list(db.scalars(stmt).all())
    return {schedule_key(log.medication_id, log.scheduled_time): log for log in logs}


def infer_dose_status(log: AdherenceLog | None, scheduled_time: datetime, now: datetime | None = None) -> str:
    if log is not None:
        return log.status
    current_utc = ensure_utc(now or utc_now())
    if ensure_utc(scheduled_time) <= current_utc - timedelta(minutes=MISSED_GRACE_MINUTES):
        return "missed"
    return "upcoming"


def is_due_dose(log: AdherenceLog | None, scheduled_time: datetime, now: datetime | None = None) -> bool:
    current_utc = ensure_utc(now or utc_now())
    return log is not None or ensure_utc(scheduled_time) <= current_utc - timedelta(minutes=MISSED_GRACE_MINUTES)


def get_window_doses(db: Session, patient: User, days: int, now: datetime | None = None) -> list[dict]:
    current_utc = ensure_utc(now or utc_now())
    patient_tz, _local_now, start_date, end_date = get_local_date_range(patient, days, current_utc)
    medications = list_active_medications(db, patient.id)
    doses = build_expected_doses(medications, patient_tz, start_date, end_date)
    start_utc, end_utc = get_window_utc_bounds(patient, days, current_utc)
    logs_lookup = get_logs_lookup(db, patient.id, start_utc, end_utc)
    for dose in doses:
        dose["log"] = logs_lookup.get(schedule_key(dose["medication"].id, dose["scheduled_time"]))
        dose["status"] = infer_dose_status(dose["log"], dose["scheduled_time"], current_utc)
    return doses


def summarize_doses(doses: list[dict], now: datetime | None = None) -> dict:
    current_utc = ensure_utc(now or utc_now())
    total_doses = 0
    taken = 0
    late = 0
    missed = 0
    per_medication: dict[int, dict[str, int | str]] = defaultdict(
        lambda: {"taken": 0, "late": 0, "missed": 0, "total_doses": 0, "name": ""}
    )

    for dose in doses:
        log = dose["log"]
        medication = dose["medication"]
        if not is_due_dose(log, dose["scheduled_time"], current_utc):
            continue

        total_doses += 1
        bucket = per_medication[medication.id]
        bucket["name"] = medication.name
        bucket["total_doses"] += 1
        status = dose["status"]

        if status == "taken":
            taken += 1
            bucket["taken"] += 1
        elif status == "late":
            late += 1
            bucket["late"] += 1
        else:
            missed += 1
            bucket["missed"] += 1

    by_medication = []
    for medication_id, bucket in per_medication.items():
        total = int(bucket["total_doses"])
        rate = round((int(bucket["taken"]) / total) * 100, 1) if total else 0.0
        by_medication.append(
            {
                "medication_id": medication_id,
                "name": bucket["name"],
                "rate": rate,
            }
        )

    adherence_rate = round((taken / total_doses) * 100, 1) if total_doses else 0.0
    return {
        "total_doses": total_doses,
        "taken": taken,
        "late": late,
        "missed": missed,
        "adherence_rate": adherence_rate,
        "by_medication": sorted(by_medication, key=lambda item: item["medication_id"]),
    }


def compute_adherence_rate(db: Session, patient_id: int, days: int) -> float:
    patient = db.get(User, patient_id)
    if patient is None:
        return 0.0
    summary = summarize_doses(get_window_doses(db, patient, days))
    return float(summary["adherence_rate"])


def upsert_adherence_log(
    db: Session,
    *,
    patient_id: int,
    medication_id: int,
    scheduled_time: datetime,
    taken_at: datetime | None,
    status: str,
    delay_minutes: int = 0,
    mood: str | None = None,
    side_effects: str | None = None,
    notes: str | None = None,
) -> AdherenceLog:
    normalized_scheduled = ensure_utc(scheduled_time)
    stmt = select(AdherenceLog).where(
        AdherenceLog.patient_id == patient_id,
        AdherenceLog.medication_id == medication_id,
        AdherenceLog.scheduled_time == normalized_scheduled,
    )
    log = db.scalar(stmt)
    if log is None:
        log = AdherenceLog(
            patient_id=patient_id,
            medication_id=medication_id,
            scheduled_time=normalized_scheduled,
        )
        db.add(log)

    log.taken_at = ensure_utc(taken_at) if taken_at else None
    log.status = status
    log.delay_minutes = max(delay_minutes, 0)
    log.mood = mood
    log.side_effects = side_effects
    log.notes = notes
    db.commit()
    db.refresh(log)
    return log


def get_recent_history(db: Session, patient_id: int, days: int) -> list[AdherenceLog]:
    patient = db.get(User, patient_id)
    if patient is None:
        return []
    start_utc, _end_utc = get_window_utc_bounds(patient, days)
    stmt = (
        select(AdherenceLog)
        .where(AdherenceLog.patient_id == patient_id, AdherenceLog.scheduled_time >= start_utc)
        .order_by(AdherenceLog.scheduled_time.desc())
    )
    return list(db.scalars(stmt).all())


def get_streak(db: Session, patient_id: int) -> dict[str, int]:
    patient = db.get(User, patient_id)
    if patient is None:
        return {"current": 0, "longest": 0}

    earliest_start = db.scalar(
        select(func.min(Medication.start_date)).where(Medication.patient_id == patient_id, Medication.is_active.is_(True))
    )
    if earliest_start is None:
        return {"current": 0, "longest": 0}

    current_utc = utc_now()
    patient_tz = get_user_timezone(patient.timezone)
    local_today = current_utc.astimezone(patient_tz).date()
    medications = list_active_medications(db, patient_id)
    doses = build_expected_doses(medications, patient_tz, earliest_start, local_today)
    start_utc = datetime.combine(earliest_start, time.min, tzinfo=patient_tz).astimezone(timezone.utc)
    end_utc = datetime.combine(local_today + timedelta(days=1), time.min, tzinfo=patient_tz).astimezone(timezone.utc)
    logs_lookup = get_logs_lookup(db, patient_id, start_utc, end_utc)

    days_with_due_data: list[tuple[date, bool]] = []
    grouped: dict[date, list[dict]] = defaultdict(list)
    for dose in doses:
        dose["log"] = logs_lookup.get(schedule_key(dose["medication"].id, dose["scheduled_time"]))
        dose["status"] = infer_dose_status(dose["log"], dose["scheduled_time"], current_utc)
        grouped[dose["local_date"]].append(dose)

    for local_date in sorted(grouped):
        due_statuses = [
            dose["status"]
            for dose in grouped[local_date]
            if is_due_dose(dose["log"], dose["scheduled_time"], current_utc)
        ]
        if not due_statuses:
            continue
        days_with_due_data.append((local_date, any(status in {"missed", "skipped"} for status in due_statuses)))

    longest = 0
    running = 0
    for _local_date, has_missed in days_with_due_data:
        if has_missed:
            running = 0
            continue
        running += 1
        longest = max(longest, running)

    current = 0
    for _local_date, has_missed in reversed(days_with_due_data):
        if has_missed:
            break
        current += 1

    return {"current": current, "longest": longest}

