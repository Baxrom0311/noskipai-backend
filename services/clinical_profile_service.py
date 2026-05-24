from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import PatientClinicalProfile, User


def get_or_create_clinical_profile(db: Session, patient: User) -> PatientClinicalProfile:
    profile = db.scalar(select(PatientClinicalProfile).where(PatientClinicalProfile.patient_id == patient.id))
    if profile is not None:
        return profile
    profile = PatientClinicalProfile(
        patient_id=patient.id,
        pregnancy_status=_default_pregnancy_status(patient),
        alcohol_use="unknown",
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def update_clinical_profile(db: Session, patient: User, payload: dict) -> PatientClinicalProfile:
    profile = get_or_create_clinical_profile(db, patient)
    if "conditions" in payload:
        profile.conditions_json = json.dumps(_clean_list(payload["conditions"]), ensure_ascii=False)
    if "allergies" in payload:
        profile.allergies_json = json.dumps(_clean_list(payload["allergies"]), ensure_ascii=False)
    for field in ("kidney_disease", "liver_disease", "pregnancy_status", "alcohol_use", "weight_kg", "notes"):
        if field in payload:
            setattr(profile, field, payload[field])
    profile.updated_at = datetime.now(timezone.utc)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def serialize_clinical_profile(profile: PatientClinicalProfile) -> dict:
    return {
        "id": profile.id,
        "patient_id": profile.patient_id,
        "conditions": _load_list(profile.conditions_json),
        "allergies": _load_list(profile.allergies_json),
        "kidney_disease": bool(profile.kidney_disease),
        "liver_disease": bool(profile.liver_disease),
        "pregnancy_status": profile.pregnancy_status,
        "alcohol_use": profile.alcohol_use,
        "weight_kg": profile.weight_kg,
        "notes": profile.notes,
        "created_at": _iso(profile.created_at),
        "updated_at": _iso(profile.updated_at),
    }


def clinical_profile_snapshot(db: Session, patient: User) -> dict:
    profile = get_or_create_clinical_profile(db, patient)
    data = serialize_clinical_profile(profile)
    data["risk_context"] = _risk_context(data)
    return data


def _default_pregnancy_status(patient: User) -> str:
    if str(patient.gender or "").lower() == "female":
        return "unknown"
    return "not_applicable"


def _clean_list(values) -> list[str]:
    if not isinstance(values, list):
        return []
    cleaned = []
    seen = set()
    for value in values:
        text = " ".join(str(value).strip().split())
        key = text.lower()
        if not text or key in seen:
            continue
        seen.add(key)
        cleaned.append(text[:120])
    return cleaned[:30]


def _load_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [str(item) for item in value if str(item).strip()] if isinstance(value, list) else []


def _risk_context(data: dict) -> list[str]:
    context = []
    if data.get("allergies"):
        context.append("allergy_history")
    if data.get("kidney_disease"):
        context.append("kidney_disease")
    if data.get("liver_disease"):
        context.append("liver_disease")
    if data.get("pregnancy_status") in {"pregnant", "planning", "unknown"}:
        context.append(f"pregnancy:{data.get('pregnancy_status')}")
    if data.get("alcohol_use") in {"weekly", "daily"}:
        context.append(f"alcohol:{data.get('alcohol_use')}")
    return context


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
