from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models import AdherenceLog, ChatMessage, DoctorPatientAssignment, FamilyConnection, Medication, Notification, RiskAssessment, User
from services.adherence_service import get_window_doses, utc_now
from services.llm_service import NEGATIVE_KEYWORDS_EN, NEGATIVE_KEYWORDS_RU, NEGATIVE_KEYWORDS_UZ


FACTOR_WEIGHTS = {
    "low_adherence_7d": 30,
    "consecutive_missed": 25,
    "negative_keywords": 20,
    "side_effects_reported": 15,
    "negative_mood_streak": 10,
    "elderly_patient": 5,
    "complex_regimen": 10,
    "long_treatment": 5,
}


def compute_rule_based_score(
    *,
    patient: dict,
    adherence_rate_7d: float,
    consecutive_missed: int,
    medications_count: int,
    treatment_days: int,
    recent_chat_messages: list[str],
    recent_moods: list[str],
    side_effects_count_7d: int,
) -> dict:
    factors: list[dict] = []
    score = 0

    if adherence_rate_7d < 70:
        score += FACTOR_WEIGHTS["low_adherence_7d"]
        factors.append(
            {
                "name": "low_adherence_7d",
                "weight": FACTOR_WEIGHTS["low_adherence_7d"],
                "description": f"So'nggi 7 kunda adherence {adherence_rate_7d:.1f}%",
                "value": adherence_rate_7d,
            }
        )

    if consecutive_missed >= 3:
        score += FACTOR_WEIGHTS["consecutive_missed"]
        factors.append(
            {
                "name": "consecutive_missed",
                "weight": FACTOR_WEIGHTS["consecutive_missed"],
                "description": f"{consecutive_missed} ketma-ket dose missed",
                "value": consecutive_missed,
            }
        )

    chat_text = " ".join(recent_chat_messages).lower()
    keyword_hits = sum(
        1
        for keyword in NEGATIVE_KEYWORDS_UZ + NEGATIVE_KEYWORDS_RU + NEGATIVE_KEYWORDS_EN
        if keyword in chat_text
    )
    if keyword_hits >= 1:
        score += FACTOR_WEIGHTS["negative_keywords"]
        factors.append(
            {
                "name": "negative_keywords",
                "weight": FACTOR_WEIGHTS["negative_keywords"],
                "description": f"AI suhbatlarda {keyword_hits} ta salbiy signal bor",
                "value": keyword_hits,
            }
        )

    if side_effects_count_7d >= 1:
        score += FACTOR_WEIGHTS["side_effects_reported"]
        factors.append(
            {
                "name": "side_effects_reported",
                "weight": FACTOR_WEIGHTS["side_effects_reported"],
                "description": f"So'nggi 7 kunda {side_effects_count_7d} marta yon ta'sir qayd etilgan",
                "value": side_effects_count_7d,
            }
        )

    negative_mood_count = sum(1 for mood in recent_moods[-5:] if mood in {"tired", "sick"})
    if negative_mood_count >= 3:
        score += FACTOR_WEIGHTS["negative_mood_streak"]
        factors.append(
            {
                "name": "negative_mood_streak",
                "weight": FACTOR_WEIGHTS["negative_mood_streak"],
                "description": f"So'nggi signalarda {negative_mood_count} ta salbiy kayfiyat",
                "value": negative_mood_count,
            }
        )

    if (patient.get("age") or 0) >= 60:
        score += FACTOR_WEIGHTS["elderly_patient"]
        factors.append(
            {
                "name": "elderly_patient",
                "weight": FACTOR_WEIGHTS["elderly_patient"],
                "description": f"{patient['age']} yosh",
                "value": patient["age"],
            }
        )

    if medications_count >= 3:
        score += FACTOR_WEIGHTS["complex_regimen"]
        factors.append(
            {
                "name": "complex_regimen",
                "weight": FACTOR_WEIGHTS["complex_regimen"],
                "description": f"{medications_count} ta faol dori",
                "value": medications_count,
            }
        )

    if treatment_days >= 90:
        score += FACTOR_WEIGHTS["long_treatment"]
        factors.append(
            {
                "name": "long_treatment",
                "weight": FACTOR_WEIGHTS["long_treatment"],
                "description": f"Davolanish {treatment_days} kundan beri davom etmoqda",
                "value": treatment_days,
            }
        )

    score = min(score, 100)
    if score < 30:
        level = "low"
    elif score < 60:
        level = "medium"
    elif score < 80:
        level = "high"
    else:
        level = "critical"
    return {"score": float(score), "level": level, "factors": factors}


def get_recent_user_messages(db: Session, patient_id: int, limit: int = 10) -> list[str]:
    stmt = (
        select(ChatMessage)
        .where(ChatMessage.user_id == patient_id, ChatMessage.role == "user")
        .order_by(ChatMessage.timestamp.desc())
        .limit(limit)
    )
    messages = list(db.scalars(stmt).all())
    return [message.content for message in reversed(messages)]


def get_recent_moods(db: Session, patient_id: int, limit: int = 5) -> list[str]:
    mood_by_day: dict[str, str] = {}

    log_stmt = (
        select(AdherenceLog)
        .where(
            AdherenceLog.patient_id == patient_id,
            AdherenceLog.mood.is_not(None),
            AdherenceLog.mood != "",
        )
        .order_by(AdherenceLog.scheduled_time.desc())
        .limit(30)
    )
    for log in db.scalars(log_stmt).all():
        day_key = log.scheduled_time.date().isoformat()
        current = mood_by_day.get(day_key)
        if current == "sick":
            continue
        if log.mood == "sick" or current is None:
            mood_by_day[day_key] = log.mood
        elif log.mood == "tired" and current == "good":
            mood_by_day[day_key] = "tired"

    chat_stmt = (
        select(ChatMessage)
        .where(ChatMessage.user_id == patient_id, ChatMessage.role == "user")
        .order_by(ChatMessage.timestamp.desc())
        .limit(20)
    )
    for message in db.scalars(chat_stmt).all():
        mood = None
        if message.content.startswith("__checkin__"):
            parts = message.content.split()
            for part in parts:
                if part.startswith("mood="):
                    mood = part.split("=", 1)[1]
                    break
        elif "[mood:" in message.content:
            start = message.content.find("[mood:") + 6
            end = message.content.find("]", start)
            if end != -1:
                mood = message.content[start:end]

        if mood is not None:
            day_key = message.timestamp.date().isoformat()
            mood_by_day[day_key] = mood

    ordered = [mood for _day, mood in sorted(mood_by_day.items(), reverse=True)]
    return list(reversed(ordered[:limit]))


def count_side_effects(db: Session, patient_id: int, days: int = 7) -> int:
    cutoff = utc_now() - timedelta(days=days)
    stmt = select(func.count()).select_from(AdherenceLog).where(
        AdherenceLog.patient_id == patient_id,
        AdherenceLog.scheduled_time >= cutoff,
        AdherenceLog.side_effects.is_not(None),
        AdherenceLog.side_effects != "",
    )
    return int(db.scalar(stmt) or 0)


def get_treatment_duration_days(db: Session, patient_id: int) -> int:
    earliest_start = db.scalar(
        select(func.min(Medication.start_date)).where(Medication.patient_id == patient_id, Medication.is_active.is_(True))
    )
    if earliest_start is None:
        return 0
    return max((utc_now().date() - earliest_start).days, 0)


def get_consecutive_missed(db: Session, patient_id: int) -> int:
    patient = db.get(User, patient_id)
    if patient is None:
        return 0
    doses = get_window_doses(db, patient, 14)
    streak = 0
    for dose in reversed(doses):
        if dose["status"] == "missed":
            streak += 1
        elif dose["status"] in {"taken", "late"}:
            break
    return streak


def get_active_medications_count(db: Session, patient_id: int) -> int:
    stmt = select(func.count()).select_from(Medication).where(
        Medication.patient_id == patient_id,
        Medication.is_active.is_(True),
    )
    return int(db.scalar(stmt) or 0)


def save_risk_assessment(db: Session, patient_id: int, score: float, level: str, factors: list[dict], ai_analysis: str | None) -> RiskAssessment:
    risk = RiskAssessment(
        patient_id=patient_id,
        risk_score=score,
        risk_level=level,
        factors=json.dumps(factors, ensure_ascii=False),
        ai_analysis=ai_analysis,
    )
    db.add(risk)
    db.commit()
    db.refresh(risk)
    return risk


def trigger_risk_notifications(db: Session, patient_id: int, level: str, score: float) -> None:
    if level not in {"high", "critical"}:
        return

    message = f"Patient uchun risk darajasi {level} ({score:.0f}/100) ga ko'tarildi."

    family_connections = db.scalars(
        select(FamilyConnection).where(
            FamilyConnection.patient_id == patient_id,
            FamilyConnection.is_approved.is_(True),
            FamilyConnection.notify_on_high_risk.is_(True),
        )
    ).all()
    doctor_assignments = db.scalars(
        select(DoctorPatientAssignment).where(
            DoctorPatientAssignment.patient_id == patient_id,
            DoctorPatientAssignment.is_active.is_(True),
        )
    ).all()

    recipients = {connection.family_member_id for connection in family_connections}
    recipients.update(assignment.doctor_id for assignment in doctor_assignments)

    created = False
    for user_id in recipients:
        recipient = db.get(User, user_id)
        db.add(
            Notification(
                user_id=user_id,
                type="risk_alert",
                channel="in_app",
                message=message,
                related_data=json.dumps({"patient_id": patient_id, "risk_level": level, "risk_score": score}),
            )
        )
        if recipient is not None and recipient.telegram_id:
            db.add(
                Notification(
                    user_id=user_id,
                    type="risk_alert",
                    channel="telegram",
                    message=message,
                    related_data=json.dumps({"patient_id": patient_id, "risk_level": level, "risk_score": score}),
                )
            )
        created = True
    if created:
        db.commit()


def assess_patient_risk(db: Session, patient_id: int, llm_service=None, language: str | None = None) -> RiskAssessment:
    patient = db.get(User, patient_id)
    if patient is None:
        raise ValueError("Patient not found")

    from services.adherence_service import compute_adherence_rate

    adherence_7d = compute_adherence_rate(db, patient_id, 7)
    consecutive_missed = get_consecutive_missed(db, patient_id)
    medications_count = get_active_medications_count(db, patient_id)
    treatment_days = get_treatment_duration_days(db, patient_id)
    recent_messages = get_recent_user_messages(db, patient_id, 10)
    recent_moods = get_recent_moods(db, patient_id, 5)
    side_effects_count = count_side_effects(db, patient_id, 7)

    result = compute_rule_based_score(
        patient={"age": patient.age, "id": patient.id},
        adherence_rate_7d=adherence_7d,
        consecutive_missed=consecutive_missed,
        medications_count=medications_count,
        treatment_days=treatment_days,
        recent_chat_messages=recent_messages,
        recent_moods=recent_moods,
        side_effects_count_7d=side_effects_count,
    )

    ai_analysis = None
    if llm_service is not None:
        ai_analysis = llm_service.analyze_risk(
            result["factors"],
            int(result["score"]),
            result["level"],
            language or patient.language,
        )

    risk = save_risk_assessment(db, patient_id, result["score"], result["level"], result["factors"], ai_analysis)
    trigger_risk_notifications(db, patient_id, result["level"], result["score"])
    return risk


def get_risk_history(db: Session, patient_id: int, days: int = 30) -> list[RiskAssessment]:
    cutoff = utc_now() - timedelta(days=days)
    stmt = (
        select(RiskAssessment)
        .where(RiskAssessment.patient_id == patient_id, RiskAssessment.created_at >= cutoff)
        .order_by(RiskAssessment.created_at.desc())
    )
    return list(db.scalars(stmt).all())
