from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import DoctorPatientAssignment, FamilyConnection, Notification, SafetySignal, User


DOCTOR_ESCALATION_REASONS = {"side_effect", "money", "depression", "asymptomatic", "confusion", "unknown"}
FAMILY_ESCALATION_REASONS = {"fatigue", "forgetfulness", "family_support", "stigma"}

RED_FLAG_HINTS = {
    "side_effect": [
        "sariq",
        "jigar",
        "qorin",
        "toshma",
        "nafas",
        "isitma",
        "qon",
        "hush",
        "jaundice",
        "rash",
        "breath",
        "fever",
        "желт",
        "сып",
        "дых",
        "температ",
    ],
    "depression": ["o'zimga zarar", "ozimga zarar", "yashagim kelmay", "suicide", "самоуб", "умереть"],
}


def trigger_chat_escalation(
    db: Session,
    *,
    patient: User,
    reason: str,
    detail: str,
    rescue_plan: dict,
) -> dict:
    """Convert a resolved treatment-barrier chat into care-team signals.

    This keeps the AI chat from being a dead-end: if the patient reveals a real
    adherence barrier, the doctor/family workflow gets a durable signal.
    """
    severity = _classify_severity(reason, detail)
    targets = _escalation_targets(reason, severity, rescue_plan)
    if not targets["doctor"] and not targets["family"]:
        return {
            "triggered": False,
            "severity": severity,
            "reason": reason,
            "doctor_notifications": 0,
            "family_notifications": 0,
            "safety_signal_id": None,
            "message": "Signal kuzatuv rejimida qoldi.",
        }

    signal = _upsert_safety_signal(db, patient=patient, reason=reason, severity=severity, detail=detail, rescue_plan=rescue_plan)
    doctor_count = _notify_doctors(db, patient=patient, reason=reason, detail=detail, severity=severity, rescue_plan=rescue_plan) if targets["doctor"] else 0
    family_count = _notify_family(db, patient=patient, reason=reason, severity=severity, rescue_plan=rescue_plan) if targets["family"] else 0
    db.commit()

    return {
        "triggered": True,
        "severity": severity,
        "reason": reason,
        "doctor_notifications": doctor_count,
        "family_notifications": family_count,
        "safety_signal_id": signal.id,
        "message": _result_message(doctor_count, family_count, severity),
    }


def trigger_crisis_escalation(db: Session, *, patient: User, message: str) -> dict:
    plan = {
        "title": "Urgent mental-health signal",
        "doctor_note": "Bemor crisis intent bildirgan. Tez follow-up kerak.",
        "family_task": "Bemor yolg'iz qolmasligini tekshiring va shifokor/tez yordam bilan bog'lanishga yordam bering.",
        "escalation": "emergency",
        "confidence": 95,
    }
    return trigger_chat_escalation(db, patient=patient, reason="depression", detail=message, rescue_plan=plan)


def trigger_candidate_medication_escalation(
    db: Session,
    *,
    patient: User,
    review: dict,
    question: str,
) -> dict:
    """Persist and notify doctors when chat detects a risky candidate medicine."""
    level = str(review.get("recommendation_level") or "review")
    if level not in {"caution", "urgent"}:
        return {
            "triggered": False,
            "severity": level,
            "reason": "candidate_medication",
            "doctor_notifications": 0,
            "family_notifications": 0,
            "safety_signal_id": None,
            "message": "Yangi dori savoli kuzatuv kartasi sifatida qoldi.",
        }

    candidate = review.get("candidate") or {}
    candidate_name = str(candidate.get("name") or "yangi dori").strip() or "yangi dori"
    questions = review.get("questions_for_doctor") or []
    primary_signal = _primary_review_signal(review)
    primary_action = str(primary_signal.get("patient_action") or "") if primary_signal else ""
    primary_question = str(primary_signal.get("doctor_question") or "") if primary_signal else ""
    action = primary_question or str(questions[0] if questions else review.get("patient_message") or "Shifokor/farmatsevt bilan tasdiqlash kerak.")
    signal = _upsert_candidate_medication_signal(
        db,
        patient=patient,
        candidate_name=candidate_name,
        severity=level,
        question=question,
        action=action,
        review=review,
        primary_signal=primary_signal,
    )
    doctor_count = _notify_candidate_medication_doctors(
        db,
        patient=patient,
        candidate_name=candidate_name,
        severity=level,
        question=question,
        action=action,
        primary_action=primary_action,
        primary_signal=primary_signal,
    )
    db.commit()
    return {
        "triggered": True,
        "severity": level,
        "reason": "candidate_medication",
        "doctor_notifications": doctor_count,
        "family_notifications": 0,
        "safety_signal_id": signal.id,
        "message": f"Medication safety signal doctor dashboardga yuborildi: doctor={doctor_count}.",
    }


def _classify_severity(reason: str, detail: str) -> str:
    folded = _fold(detail)
    if reason == "depression":
        if any(_fold(hint) in folded for hint in RED_FLAG_HINTS["depression"]):
            return "critical"
        return "urgent"
    if reason == "side_effect":
        if any(_fold(hint) in folded for hint in RED_FLAG_HINTS["side_effect"]):
            return "urgent"
        return "caution"
    if reason in {"money", "asymptomatic", "confusion", "unknown"}:
        return "caution"
    return "review"


def _escalation_targets(reason: str, severity: str, rescue_plan: dict) -> dict[str, bool]:
    plan_target = str(rescue_plan.get("escalation") or "")
    doctor = plan_target in {"doctor", "emergency"} or reason in DOCTOR_ESCALATION_REASONS or severity in {"urgent", "critical"}
    family = plan_target == "family" or reason in FAMILY_ESCALATION_REASONS or severity in {"urgent", "critical"}
    return {"doctor": doctor, "family": family}


def _upsert_safety_signal(
    db: Session,
    *,
    patient: User,
    reason: str,
    severity: str,
    detail: str,
    rescue_plan: dict,
) -> SafetySignal:
    rule_code = f"chat_rescue:{reason}"
    related_data = {
        "patient_id": patient.id,
        "root_cause": reason,
        "detail": detail,
        "rescue_plan": rescue_plan,
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    signal = db.scalar(
        select(SafetySignal).where(
            SafetySignal.patient_id == patient.id,
            SafetySignal.rule_code == rule_code,
            SafetySignal.status == "active",
        )
    )
    if signal is None:
        signal = SafetySignal(
            patient_id=patient.id,
            rule_code=rule_code,
            source="chat_rescue",
            severity=severity,
            title=str(rescue_plan.get("title") or "Chat rescue signal"),
            message=_signal_message(patient, reason, detail),
            action=str(rescue_plan.get("doctor_note") or rescue_plan.get("family_task") or "Follow-up kerak."),
            related_data=json.dumps(related_data, ensure_ascii=False),
            status="active",
        )
        db.add(signal)
        db.flush()
        return signal

    signal.severity = severity
    signal.title = str(rescue_plan.get("title") or signal.title)
    signal.message = _signal_message(patient, reason, detail)
    signal.action = str(rescue_plan.get("doctor_note") or rescue_plan.get("family_task") or signal.action)
    signal.related_data = json.dumps(related_data, ensure_ascii=False)
    signal.updated_at = datetime.now(timezone.utc)
    db.add(signal)
    db.flush()
    return signal


def _notify_doctors(db: Session, *, patient: User, reason: str, detail: str, severity: str, rescue_plan: dict) -> int:
    assignments = db.scalars(
        select(DoctorPatientAssignment).where(
            DoctorPatientAssignment.patient_id == patient.id,
            DoctorPatientAssignment.is_active.is_(True),
        )
    ).all()
    message = (
        f"NoSkipAI signal: {patient.full_name} uchun {rescue_plan.get('title', 'chat rescue')} "
        f"({severity}). Detail: {detail[:160]}. Tavsiya: {rescue_plan.get('doctor_note', 'follow-up kerak')}"
    )
    count = 0
    for assignment in assignments:
        doctor = db.get(User, assignment.doctor_id)
        if doctor is None:
            continue
        count += _queue_notification(
            db,
            user=doctor,
            notification_type="chat_escalation",
            message=message,
            related_data={"patient_id": patient.id, "root_cause": reason, "severity": severity, "target": "doctor"},
        )
    return count


def _notify_family(db: Session, *, patient: User, reason: str, severity: str, rescue_plan: dict) -> int:
    connections = db.scalars(
        select(FamilyConnection).where(
            FamilyConnection.patient_id == patient.id,
            FamilyConnection.is_approved.is_(True),
            FamilyConnection.notify_on_high_risk.is_(True),
        )
    ).all()
    if patient.privacy_mode:
        message = (
            "NoSkipAI: bugungi sog'liq rejasida muloyim qo'llab-quvvatlash kerak. "
            "Kasallik nomini tilga olmasdan, bemorga yaqin bo'ling."
        )
    else:
        message = f"NoSkipAI: {patient.full_name}ga bugun yordam kerak. Vazifa: {rescue_plan.get('family_task', 'muloyim eslatma bering')}"
    count = 0
    for connection in connections:
        family = db.get(User, connection.family_member_id)
        if family is None:
            continue
        count += _queue_notification(
            db,
            user=family,
            notification_type="chat_escalation",
            message=message,
            related_data={"patient_id": patient.id, "root_cause": reason, "severity": severity, "target": "family"},
        )
    return count


def _upsert_candidate_medication_signal(
    db: Session,
    *,
    patient: User,
    candidate_name: str,
    severity: str,
    question: str,
    action: str,
    review: dict,
    primary_signal: dict | None,
) -> SafetySignal:
    rule_code = f"candidate_medication:{_fold(candidate_name)}"
    related_data = {
        "patient_id": patient.id,
        "candidate_name": candidate_name,
        "question": question,
        "primary_signal": primary_signal or {},
        "review": review,
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    title = f"Yangi dori safety: {candidate_name}"
    signal_issue = str((primary_signal or {}).get("issue") or "").strip()
    signal_action = str((primary_signal or {}).get("patient_action") or "").strip()
    if signal_issue:
        message = (
            f"{patient.full_name} {candidate_name} haqida so'radi. "
            f"Asosiy signal: {signal_issue} "
            f"Bemor uchun qadam: {signal_action or 'shifokor/farmatsevt bilan tasdiqlash.'}"
        )
    else:
        message = f"{patient.full_name} chatda yangi dori haqida so'radi: {question[:240]}"
    signal = db.scalar(
        select(SafetySignal).where(
            SafetySignal.patient_id == patient.id,
            SafetySignal.rule_code == rule_code,
            SafetySignal.status == "active",
        )
    )
    if signal is None:
        signal = SafetySignal(
            patient_id=patient.id,
            rule_code=rule_code,
            source="candidate_medication",
            severity=severity,
            title=title,
            message=message,
            action=action,
            related_data=json.dumps(related_data, ensure_ascii=False),
            status="active",
        )
        db.add(signal)
        db.flush()
        return signal

    signal.severity = severity
    signal.title = title
    signal.message = message
    signal.action = action
    signal.related_data = json.dumps(related_data, ensure_ascii=False)
    signal.updated_at = datetime.now(timezone.utc)
    db.add(signal)
    db.flush()
    return signal


def _notify_candidate_medication_doctors(
    db: Session,
    *,
    patient: User,
    candidate_name: str,
    severity: str,
    question: str,
    action: str,
    primary_action: str,
    primary_signal: dict | None,
) -> int:
    assignments = db.scalars(
        select(DoctorPatientAssignment).where(
            DoctorPatientAssignment.patient_id == patient.id,
            DoctorPatientAssignment.is_active.is_(True),
        )
    ).all()
    signal_issue = str((primary_signal or {}).get("issue") or "").strip()
    if signal_issue:
        message = (
            f"NoSkipAI medication safety: {patient.full_name} {candidate_name} haqida so'radi ({severity}). "
            f"Signal: {signal_issue}. Bemor qadam: {primary_action or action}"
        )
    else:
        message = (
            f"NoSkipAI medication safety: {patient.full_name} {candidate_name} haqida so'radi ({severity}). "
            f"Savol: {question[:160]}. Tekshiruv: {action}"
        )
    count = 0
    for assignment in assignments:
        doctor = db.get(User, assignment.doctor_id)
        if doctor is None:
            continue
        count += _queue_notification(
            db,
            user=doctor,
            notification_type="medication_safety_alert",
            message=message,
            related_data={
                "patient_id": patient.id,
                "candidate_name": candidate_name,
                "severity": severity,
                "primary_signal": primary_signal or {},
                "target": "doctor",
            },
        )
    return count


def _queue_notification(
    db: Session,
    *,
    user: User,
    notification_type: str,
    message: str,
    related_data: dict,
) -> int:
    created = 0
    payload = json.dumps(related_data, ensure_ascii=False, sort_keys=True)
    if not _has_recent_notification(db, user.id, notification_type, payload):
        db.add(Notification(user_id=user.id, type=notification_type, channel="in_app", message=message, related_data=payload))
        created += 1
    if user.telegram_id and not _has_recent_notification(db, user.id, notification_type, payload, channel="telegram"):
        db.add(Notification(user_id=user.id, type=notification_type, channel="telegram", message=message, related_data=payload))
        created += 1
    return created


def _primary_review_signal(review: dict) -> dict | None:
    signals = [*(review.get("potential_interactions") or []), *(review.get("contraindication_flags") or [])]
    if not signals:
        return None
    rank = {"urgent": 0, "critical": 0, "caution": 1, "review": 2}
    return sorted(signals, key=lambda item: rank.get(str(item.get("severity") or ""), 9))[0]


def _has_recent_notification(db: Session, user_id: int, notification_type: str, payload: str, channel: str = "in_app") -> bool:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=6)
    return (
        db.scalar(
            select(Notification.id).where(
                Notification.user_id == user_id,
                Notification.type == notification_type,
                Notification.channel == channel,
                Notification.related_data == payload,
                Notification.sent_at >= cutoff,
            )
        )
        is not None
    )


def _signal_message(patient: User, reason: str, detail: str) -> str:
    return f"{patient.full_name} chatda davolanish to'sig'ini bildirdi: {reason}. Detail: {detail[:300]}"


def _result_message(doctor_count: int, family_count: int, severity: str) -> str:
    if severity == "critical":
        return "Critical signal yaratildi; doctor va yaqinlar loopga qo'shildi."
    if doctor_count or family_count:
        return f"Care-team signal yaratildi: doctor={doctor_count}, family={family_count}."
    return "Safety signal saqlandi; notification yuborilmadi."


def _fold(value: str) -> str:
    return (
        value.lower()
        .replace("'", "")
        .replace("`", "")
        .replace("ʼ", "")
        .replace("‘", "")
        .replace("’", "")
        .replace("ʻ", "")
    )
