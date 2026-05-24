from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy import func
from sqlalchemy.orm import Session

from models import AdherenceLog, RiskAssessment, User
from services.adherence_service import (
    compute_adherence_rate,
    get_recent_history,
    get_streak,
    get_user_timezone,
    get_window_doses,
    summarize_doses,
    utc_now,
)


RISK_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def get_latest_risk_assessment(db: Session, patient_id: int) -> RiskAssessment | None:
    stmt = (
        select(RiskAssessment)
        .where(RiskAssessment.patient_id == patient_id)
        .order_by(RiskAssessment.created_at.desc())
        .limit(1)
    )
    return db.scalar(stmt)


def risk_level_sort_value(level: str | None) -> int:
    return RISK_ORDER.get((level or "low").lower(), 0)


def _trend_from_rates(current_rate: float, previous_rate: float) -> str:
    if current_rate - previous_rate > 5:
        return "improving"
    if previous_rate - current_rate > 5:
        return "declining"
    return "stable"


def get_patient_dashboard(db: Session, patient_id: int) -> dict:
    patient = db.get(User, patient_id)
    if patient is None:
        return {
            "today": {"scheduled": 0, "taken": 0, "upcoming": 0, "missed": 0},
            "week": {"adherence_rate": 0.0, "trend": "stable", "by_day": []},
            "month": {"adherence_rate": 0.0},
            "streak": {"current": 0, "longest": 0},
            "risk": {"current_score": 0.0, "current_level": "low"},
        }

    now = utc_now()
    patient_tz = get_user_timezone(patient.timezone)
    local_today = now.astimezone(patient_tz).date()

    today_doses = get_window_doses(db, patient, 1, now)
    today_taken = sum(1 for dose in today_doses if dose["status"] in {"taken", "late"})
    today_missed = sum(1 for dose in today_doses if dose["status"] in {"missed", "skipped"})
    today_upcoming = sum(1 for dose in today_doses if dose["status"] == "upcoming")
    today = {
        "scheduled": len(today_doses),
        "taken": today_taken,
        "upcoming": today_upcoming,
        "missed": today_missed,
    }

    week_doses = get_window_doses(db, patient, 7, now)
    previous_week_end = now - timedelta(days=7)
    previous_week_patient = db.get(User, patient_id)
    previous_week_doses = get_window_doses(db, previous_week_patient, 7, previous_week_end) if previous_week_patient else []
    week_summary = summarize_doses(week_doses, now)
    previous_week_summary = summarize_doses(previous_week_doses, previous_week_end)

    by_day = []
    for offset in range(6, -1, -1):
        target_date = local_today - timedelta(days=offset)
        day_doses = [dose for dose in week_doses if dose["local_date"] == target_date]
        day_summary = summarize_doses(day_doses, now)
        by_day.append({"date": target_date.isoformat(), "rate": day_summary["adherence_rate"]})

    month_summary = summarize_doses(get_window_doses(db, patient, 30, now), now)
    latest_risk = get_latest_risk_assessment(db, patient_id)
    streak = get_streak(db, patient_id)

    return {
        "today": today,
        "week": {
            "adherence_rate": week_summary["adherence_rate"],
            "trend": _trend_from_rates(week_summary["adherence_rate"], previous_week_summary["adherence_rate"]),
            "by_day": by_day,
        },
        "month": {"adherence_rate": month_summary["adherence_rate"]},
        "streak": streak,
        "risk": {
            "current_score": float(latest_risk.risk_score) if latest_risk else 0.0,
            "current_level": latest_risk.risk_level if latest_risk else "low",
        },
    }


def get_last_taken_at(db: Session, patient_id: int):
    history = get_recent_history(db, patient_id, 30)
    for log in history:
        if log.taken_at:
            return log.taken_at
    return None


def serialize_risk_assessment(risk: RiskAssessment | None) -> dict | None:
    if risk is None:
        return None
    try:
        factors = json.loads(risk.factors)
    except json.JSONDecodeError:
        factors = []
    return {
        "risk_score": float(risk.risk_score),
        "risk_level": risk.risk_level,
        "factors": factors,
        "ai_analysis": risk.ai_analysis,
        "created_at": risk.created_at,
    }


def get_platform_impact_metrics(db: Session) -> dict:
    """Aggregate AI impact metrics across the platform — for demo/pitch."""
    from models import ChatMessage, DoctorReview, Notification, SafetySignal

    total_patients = db.scalar(select(func.count(User.id)).where(User.role == "patient")) or 0
    total_chats = db.scalar(select(func.count(ChatMessage.id))) or 0
    total_doses = db.scalar(select(func.count(AdherenceLog.id))) or 0
    taken_doses = db.scalar(select(func.count(AdherenceLog.id)).where(AdherenceLog.status.in_(["taken", "late"]))) or 0
    safety_signals = db.scalar(select(func.count(SafetySignal.id))) or 0
    reviewed_signals = db.scalar(select(func.count(DoctorReview.id))) or 0
    escalated = db.scalar(select(func.count(SafetySignal.id)).where(SafetySignal.doctor_review_status == "escalated")) or 0
    notifications_sent = db.scalar(select(func.count(Notification.id))) or 0

    adherence_rate = round((taken_doses / total_doses * 100) if total_doses else 0, 1)

    return {
        "patients": total_patients,
        "ai_conversations": total_chats,
        "total_doses_tracked": total_doses,
        "adherence_rate_percent": adherence_rate,
        "safety_signals_detected": safety_signals,
        "doctor_reviews_completed": reviewed_signals,
        "escalations_triggered": escalated,
        "notifications_sent": notifications_sent,
    }

