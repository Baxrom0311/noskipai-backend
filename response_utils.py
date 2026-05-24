from __future__ import annotations

import json
from datetime import datetime, timezone

from models import AdherenceLog, Medication, RiskAssessment, User
from services.adherence_service import parse_medication_times


def utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc).replace(microsecond=0)
    return value.isoformat().replace("+00:00", "Z")


def serialize_user(user: User) -> dict:
    return {
        "id": user.id,
        "full_name": user.full_name,
        "phone": user.phone,
        "telegram_id": user.telegram_id,
        "role": user.role,
        "age": user.age,
        "gender": user.gender,
        "language": user.language,
        "timezone": user.timezone,
        "privacy_mode": bool(getattr(user, "privacy_mode", False)),
        "created_at": utc_iso(user.created_at),
    }


def serialize_medication(medication: Medication) -> dict:
    active_ingredients = _json_or_default(getattr(medication, "active_ingredients", None), [])
    drug_snapshot = _json_or_default(getattr(medication, "drug_knowledge_snapshot", None), None)
    return {
        "id": medication.id,
        "patient_id": medication.patient_id,
        "name": medication.name,
        "dosage": medication.dosage,
        "frequency": medication.frequency,
        "times": parse_medication_times(medication.times),
        "start_date": medication.start_date.isoformat(),
        "end_date": medication.end_date.isoformat() if medication.end_date else None,
        "instructions": medication.instructions,
        "disease": medication.disease,
        "rxcui": getattr(medication, "rxcui", None),
        "rxnorm_name": getattr(medication, "rxnorm_name", None),
        "active_ingredients": active_ingredients if isinstance(active_ingredients, list) else [],
        "drug_source": getattr(medication, "drug_source", None),
        "drug_knowledge_snapshot": drug_snapshot if isinstance(drug_snapshot, dict) else None,
        "knowledge_checked_at": utc_iso(getattr(medication, "knowledge_checked_at", None)),
        "is_active": medication.is_active,
        "created_at": utc_iso(medication.created_at),
    }


def serialize_adherence_log(log: AdherenceLog) -> dict:
    return {
        "id": log.id,
        "medication_id": log.medication_id,
        "patient_id": log.patient_id,
        "scheduled_time": utc_iso(log.scheduled_time),
        "taken_at": utc_iso(log.taken_at),
        "status": log.status,
        "delay_minutes": log.delay_minutes,
        "notes": log.notes,
        "mood": log.mood,
        "side_effects": log.side_effects,
        "created_at": utc_iso(log.created_at),
    }


def serialize_risk_assessment(risk: RiskAssessment) -> dict:
    try:
        factors = json.loads(risk.factors)
    except json.JSONDecodeError:
        factors = []
    return {
        "id": risk.id,
        "patient_id": risk.patient_id,
        "risk_score": float(risk.risk_score),
        "risk_level": risk.risk_level,
        "factors": factors,
        "ai_analysis": risk.ai_analysis,
        "created_at": utc_iso(risk.created_at),
    }


def _json_or_default(raw: str | None, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default
