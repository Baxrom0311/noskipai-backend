from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from dependencies import DbSession, require_role
from response_utils import serialize_risk_assessment
from services.analytics_service import get_latest_risk_assessment
from services.llm_service import get_llm_service
from services.risk_service import assess_patient_risk, get_risk_history


router = APIRouter(prefix="/risk", tags=["Risk"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


@router.post("/assess")
def assess_risk(db: DbSession, current_user=Depends(require_role("patient"))):
    """Re-run risk assessment for the authenticated patient."""
    llm = get_llm_service()
    risk = assess_patient_risk(db, current_user.id, llm, current_user.language)
    return {"data": serialize_risk_assessment(risk)}


@router.get("/current")
def current_risk(db: DbSession, current_user=Depends(require_role("patient"))):
    """Return the latest risk assessment for the authenticated patient."""
    latest = get_latest_risk_assessment(db, current_user.id)
    if latest is None:
        llm = get_llm_service()
        latest = assess_patient_risk(db, current_user.id, llm, current_user.language)
    return {"data": serialize_risk_assessment(latest)}


@router.get("/history")
def risk_history(db: DbSession, days: int = 30, current_user=Depends(require_role("patient"))):
    """Return historical risk assessments for the authenticated patient."""
    history = get_risk_history(db, current_user.id, days)
    return {"data": [serialize_risk_assessment(item) for item in history]}
