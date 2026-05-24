from fastapi import APIRouter, Depends

from dependencies import DbSession, require_role
from services.analytics_service import get_patient_dashboard, get_platform_impact_metrics


router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/patient/me")
def patient_dashboard(db: DbSession, current_user=Depends(require_role("patient"))):
    """Return the authenticated patient's dashboard analytics."""
    return {"data": get_patient_dashboard(db, current_user.id)}


@router.get("/platform/impact")
def platform_impact(db: DbSession, current_user=Depends(require_role("doctor"))):
    """AI impact metrics: interventions, escalations, safety signals — for pitch/demo."""
    return {"data": get_platform_impact_metrics(db)}
