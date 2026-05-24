from __future__ import annotations

import json
import logging

from models import Medication
from sqlalchemy import select
from sqlalchemy.orm import Session
from services.adherence_service import parse_medication_times, utc_now
from services.drug_knowledge_service import get_drug_knowledge


logger = logging.getLogger(__name__)


def build_drug_snapshot(
    name: str,
    dosage: str,
    *,
    language: str = "uz",
    doses_per_day: int | None = None,
    include_label: bool = False,
) -> dict:
    """Build a compact, DB-storable medication knowledge snapshot from official adapters."""
    knowledge = get_drug_knowledge(
        name,
        dosage,
        language=language,
        include_label=include_label,
        doses_per_day=doses_per_day,
    )
    return {
        "query": knowledge.get("query"),
        "normalized_query": knowledge.get("normalized_query"),
        "rxcui": knowledge.get("rxcui"),
        "rxnorm_name": knowledge.get("rxnorm_name"),
        "term_type": knowledge.get("term_type"),
        "ingredients": knowledge.get("ingredients") or [],
        "daily_dose_review": knowledge.get("daily_dose_review") or {},
        "administration_review": knowledge.get("administration_review") or {},
        "label_evidence": knowledge.get("label_evidence") or {},
        "official_sources": knowledge.get("official_sources") or [],
        "patient_summary": knowledge.get("patient_summary"),
        "warnings": knowledge.get("warnings") or [],
        "questions_for_doctor": knowledge.get("questions_for_doctor") or [],
        "source": knowledge.get("source"),
        "disclaimer": knowledge.get("disclaimer"),
        "checked_at": utc_now().isoformat(),
    }


def apply_drug_snapshot(medication: Medication, *, language: str = "uz") -> None:
    """Attach drug intelligence metadata to a medication without failing the save flow."""
    try:
        doses_per_day = len(parse_medication_times(medication.times))
        snapshot = build_drug_snapshot(
            medication.name,
            medication.dosage,
            language=language,
            doses_per_day=doses_per_day,
        )
    except Exception as exc:
        logger.warning("Medication drug snapshot failed for %s: %s", medication.name, exc)
        return

    medication.rxcui = snapshot.get("rxcui")
    medication.rxnorm_name = snapshot.get("rxnorm_name")
    medication.active_ingredients = json.dumps(snapshot.get("ingredients") or [], ensure_ascii=False)
    medication.drug_source = snapshot.get("source")
    medication.drug_knowledge_snapshot = json.dumps(snapshot, ensure_ascii=False)
    medication.knowledge_checked_at = utc_now()


def refresh_full_drug_knowledge(medication: Medication, *, language: str = "uz") -> dict:
    """Fetch full official label knowledge for a saved medication and persist the snapshot."""
    doses_per_day = len(parse_medication_times(medication.times))
    knowledge = get_drug_knowledge(
        medication.name,
        medication.dosage,
        language=language,
        include_label=True,
        doses_per_day=doses_per_day,
    )
    snapshot = {
        "query": knowledge.get("query"),
        "normalized_query": knowledge.get("normalized_query"),
        "rxcui": knowledge.get("rxcui"),
        "rxnorm_name": knowledge.get("rxnorm_name"),
        "term_type": knowledge.get("term_type"),
        "ingredients": knowledge.get("ingredients") or [],
        "daily_dose_review": knowledge.get("daily_dose_review") or {},
        "administration_review": knowledge.get("administration_review") or {},
        "label_evidence": knowledge.get("label_evidence") or {},
        "official_sources": knowledge.get("official_sources") or [],
        "patient_summary": knowledge.get("patient_summary"),
        "warnings": knowledge.get("warnings") or [],
        "questions_for_doctor": knowledge.get("questions_for_doctor") or [],
        "source": knowledge.get("source"),
        "disclaimer": knowledge.get("disclaimer"),
        "checked_at": utc_now().isoformat(),
    }
    medication.rxcui = knowledge.get("rxcui")
    medication.rxnorm_name = knowledge.get("rxnorm_name")
    medication.active_ingredients = json.dumps(knowledge.get("ingredients") or [], ensure_ascii=False)
    medication.drug_source = knowledge.get("source")
    medication.drug_knowledge_snapshot = json.dumps(snapshot, ensure_ascii=False)
    medication.knowledge_checked_at = utc_now()
    return knowledge


def backfill_missing_drug_snapshots(db: Session, *, limit: int = 25) -> int:
    """Populate metadata for existing demo medications after lightweight schema upgrades."""
    medications = list(
        db.scalars(
            select(Medication)
            .where(
                Medication.is_active.is_(True),
                Medication.drug_knowledge_snapshot.is_(None),
            )
            .order_by(Medication.created_at.asc())
            .limit(limit)
        ).all()
    )
    for medication in medications:
        language = getattr(getattr(medication, "patient", None), "language", None) or "uz"
        apply_drug_snapshot(medication, language=language)
        db.add(medication)
    if medications:
        db.commit()
    return len(medications)


def medication_snapshot_for_analysis(medication: Medication, *, language: str = "uz", doses_per_day: int | None = None) -> dict | None:
    """Return a normalized knowledge object from the DB snapshot, or None if unavailable."""
    snapshot = _loads(getattr(medication, "drug_knowledge_snapshot", None))
    ingredients = _loads(getattr(medication, "active_ingredients", None))
    rxcui = getattr(medication, "rxcui", None) or snapshot.get("rxcui")
    rxnorm_name = getattr(medication, "rxnorm_name", None) or snapshot.get("rxnorm_name")
    if not (rxcui or rxnorm_name or ingredients):
        return None

    if not isinstance(ingredients, list):
        ingredients = snapshot.get("ingredients") or []
    return {
        "query": medication.name,
        "normalized_query": snapshot.get("normalized_query") or rxnorm_name or medication.name,
        "rxcui": rxcui,
        "rxnorm_name": rxnorm_name,
        "term_type": snapshot.get("term_type"),
        "ingredients": ingredients,
        "daily_dose_review": snapshot.get("daily_dose_review") or {},
        "administration_review": snapshot.get("administration_review") or {},
        "label_evidence": snapshot.get("label_evidence") or {},
        "official_sources": snapshot.get("official_sources") or [],
        "patient_summary": snapshot.get("patient_summary"),
        "warnings": snapshot.get("warnings") or [],
        "questions_for_doctor": snapshot.get("questions_for_doctor") or [],
        "disclaimer": snapshot.get("disclaimer"),
        "source": snapshot.get("source") or getattr(medication, "drug_source", None) or "Medication DB snapshot",
        "language": language,
        "doses_per_day": doses_per_day,
    }


def _loads(raw: str | None):
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
