from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from models import User
from services.clinical_rule_engine_service import evaluate_patient_rules
from services.risk_service import assess_patient_risk


logger = logging.getLogger(__name__)


def refresh_patient_decision_state(db: Session, patient: User, *, refresh_risk: bool = True) -> dict:
    """Refresh persisted safety/risk state after a medication or adherence mutation.

    The caller's primary action must not fail just because an AI/safety refresh fails,
    so this function catches and reports errors instead of raising.
    """
    result: dict = {"safety_refreshed": False, "risk_refreshed": False, "errors": []}
    try:
        evaluation = evaluate_patient_rules(db, patient, persist=True)
        result["safety_refreshed"] = True
        result["active_safety_signals"] = len(evaluation.get("stored_signals") or [])
    except Exception as exc:
        logger.warning("Patient safety refresh failed for user=%s: %s", patient.id, exc)
        result["errors"].append("safety_refresh_failed")

    if refresh_risk:
        try:
            risk = assess_patient_risk(db, patient.id, language=patient.language)
            result["risk_refreshed"] = True
            result["risk_level"] = risk.risk_level
            result["risk_score"] = float(risk.risk_score)
        except Exception as exc:
            logger.warning("Patient risk refresh failed for user=%s: %s", patient.id, exc)
            result["errors"].append("risk_refresh_failed")

    return result
