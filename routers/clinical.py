from __future__ import annotations

from fastapi import APIRouter, Depends

from dependencies import DbSession, require_role
from services.clinical_rule_engine_service import evaluate_patient_rules


router = APIRouter(prefix="/clinical", tags=["Clinical Rule Engine"])


@router.get("/safety-signals")
def safety_signals(db: DbSession, current_user=Depends(require_role("patient"))):
    """Evaluate live medication safety signals without persisting new rows."""
    return {"data": evaluate_patient_rules(db, current_user, persist=False)}


@router.post("/safety-signals/evaluate")
def evaluate_safety_signals(db: DbSession, current_user=Depends(require_role("patient"))):
    """Evaluate and persist active safety signals for follow-up workflows."""
    return {"data": evaluate_patient_rules(db, current_user, persist=True)}
