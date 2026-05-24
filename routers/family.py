from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select

from config import get_settings
from dependencies import CurrentUser, DbSession, require_role
from models import DoctorPatientAssignment, FamilyConnection, FamilyObservation, User
from schemas.family_observation import FamilyObservationCreate
from schemas.family import FamilyConnectCreate
from services.analytics_service import get_last_taken_at, get_latest_risk_assessment, get_patient_dashboard
from services.observation_service import detect_signal_mismatch, record_observation, serialize_observation
from response_utils import serialize_user, utc_iso


router = APIRouter(prefix="/family", tags=["Family"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


def _approved_family_connection(db: DbSession, patient_id: int, family_member_id: int) -> FamilyConnection | None:
    return db.scalar(
        select(FamilyConnection).where(
            FamilyConnection.patient_id == patient_id,
            FamilyConnection.family_member_id == family_member_id,
            FamilyConnection.is_approved.is_(True),
        )
    )


def _can_view_patient(db: DbSession, patient_id: int, current_user: CurrentUser) -> bool:
    if current_user.role == "patient":
        return current_user.id == patient_id
    if current_user.role == "family":
        return _approved_family_connection(db, patient_id, current_user.id) is not None
    if current_user.role == "doctor":
        assignment = db.scalar(
            select(DoctorPatientAssignment).where(
                DoctorPatientAssignment.patient_id == patient_id,
                DoctorPatientAssignment.doctor_id == current_user.id,
                DoctorPatientAssignment.is_active.is_(True),
            )
        )
        return assignment is not None
    return False


@router.post("/connect", status_code=status.HTTP_201_CREATED)
def connect_family_member(payload: FamilyConnectCreate, db: DbSession, current_user: CurrentUser):
    """Create a pending family connection from a patient to an existing family account."""
    if current_user.role != "patient":
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Faqat bemor family connection yarata oladi")

    target = db.scalar(select(User).where(User.phone == payload.phone))
    if target is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "USER_NOT_FOUND", "Bu telefon bo'yicha foydalanuvchi topilmadi")
    if target.id == current_user.id:
        raise _http_error(status.HTTP_400_BAD_REQUEST, "INVALID_CONNECTION", "O'zingizga ulana olmaysiz")
    if target.role == "doctor":
        raise _http_error(status.HTTP_400_BAD_REQUEST, "USE_DOCTOR_ASSIGNMENT", "Doctor uchun doctor assignment ishlating")

    existing = db.scalar(
        select(FamilyConnection).where(
            FamilyConnection.patient_id == current_user.id,
            FamilyConnection.family_member_id == target.id,
        )
    )
    if existing is not None:
        existing.relationship = payload.relationship
        db.add(existing)
        db.commit()
        db.refresh(existing)
        return {"data": {"id": existing.id, "is_approved": existing.is_approved}}

    connection = FamilyConnection(
        patient_id=current_user.id,
        family_member_id=target.id,
        relationship=payload.relationship,
        is_approved=get_settings().demo_auto_approve_family_connections,
    )
    db.add(connection)
    db.commit()
    db.refresh(connection)
    return {"data": {"id": connection.id, "is_approved": connection.is_approved}}


@router.get("/list")
def list_family_connections(db: DbSession, current_user: CurrentUser):
    """List both inbound and outbound family relationships for the authenticated user."""
    connections = list(
        db.scalars(
            select(FamilyConnection).where(
                or_(
                    FamilyConnection.patient_id == current_user.id,
                    FamilyConnection.family_member_id == current_user.id,
                )
            )
        ).all()
    )

    data = []
    for connection in connections:
        patient = db.get(User, connection.patient_id)
        family_member = db.get(User, connection.family_member_id)
        role_in_connection = "patient" if connection.patient_id == current_user.id else "family"
        data.append(
            {
                "id": connection.id,
                "relationship": connection.relationship,
                "is_approved": connection.is_approved,
                "notify_on_miss": connection.notify_on_miss,
                "notify_on_high_risk": connection.notify_on_high_risk,
                "role_in_connection": role_in_connection,
                "patient": serialize_user(patient) if patient else None,
                "family_member": serialize_user(family_member) if family_member else None,
            }
        )
    return {"data": data}


@router.post("/approve/{connection_id}")
def approve_connection(connection_id: int, db: DbSession, current_user: CurrentUser):
    """Approve a pending family connection as the invited family member."""
    connection = db.get(FamilyConnection, connection_id)
    if connection is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "CONNECTION_NOT_FOUND", "Connection topilmadi")
    if connection.family_member_id != current_user.id:
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Faqat family member approval qila oladi")

    connection.is_approved = True
    db.add(connection)
    db.commit()
    db.refresh(connection)
    return {"data": {"id": connection.id, "is_approved": connection.is_approved}}


@router.delete("/{connection_id}")
def delete_connection(connection_id: int, db: DbSession, current_user: CurrentUser):
    """Delete a family connection as either the patient or the family member."""
    connection = db.get(FamilyConnection, connection_id)
    if connection is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "CONNECTION_NOT_FOUND", "Connection topilmadi")
    if current_user.id not in {connection.patient_id, connection.family_member_id}:
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu connectionni o'chirishga ruxsat yo'q")

    db.delete(connection)
    db.commit()
    return {"data": {"deleted": True, "id": connection_id}}


@router.get("/patient-status")
def family_patient_status(
    db: DbSession,
    current_user=Depends(require_role("family")),
    patient_id: int | None = Query(default=None),
):
    """Return a connected patient's current status for an approved family member."""
    stmt = select(FamilyConnection).where(
        FamilyConnection.family_member_id == current_user.id,
        FamilyConnection.is_approved.is_(True),
    )
    connections = list(db.scalars(stmt).all())
    if not connections:
        raise _http_error(status.HTTP_404_NOT_FOUND, "NO_APPROVED_CONNECTION", "Tasdiqlangan patient connection topilmadi")

    target_connection = None
    if patient_id is not None:
        target_connection = next((connection for connection in connections if connection.patient_id == patient_id), None)
    else:
        target_connection = connections[0]

    if target_connection is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "PATIENT_NOT_FOUND", "Patient connection topilmadi")

    patient = db.get(User, target_connection.patient_id)
    dashboard = get_patient_dashboard(db, patient.id)
    risk = get_latest_risk_assessment(db, patient.id)
    alerts = []
    if dashboard["today"]["missed"] > 0:
        alerts.append("Bugungi missed dose mavjud")
    if risk and risk.risk_level in {"high", "critical"}:
        alerts.append("Risk darajasi yuqori")

    return {
        "data": {
            "patient_name": patient.full_name,
            "today_status": dashboard["today"],
            "adherence_rate_7d": dashboard["week"]["adherence_rate"],
            "current_risk_level": risk.risk_level if risk else "low",
            "last_taken_at": utc_iso(get_last_taken_at(db, patient.id)),
            "alerts": alerts,
        }
    }


@router.post("/observations", status_code=status.HTTP_201_CREATED)
def create_family_observation(
    payload: FamilyObservationCreate,
    db: DbSession,
    current_user=Depends(require_role("family")),
):
    """Record a daily family-as-sensor signal for an approved patient connection."""
    if _approved_family_connection(db, payload.patient_id, current_user.id) is None:
        raise _http_error(status.HTTP_403_FORBIDDEN, "NO_APPROVED_CONNECTION", "Bu patient uchun family connection tasdiqlanmagan")
    observation = record_observation(
        db,
        family_member_id=current_user.id,
        patient_id=payload.patient_id,
        mood_signal=payload.mood_signal,
        took_medication=payload.took_medication,
        notes=payload.notes,
        observed_date=payload.date,
    )
    mismatch = detect_signal_mismatch(db, payload.patient_id, observation.date)
    return {"data": {"observation": serialize_observation(observation), "mismatch": mismatch}}


@router.get("/observations/{patient_id}")
def list_family_observations(
    patient_id: int,
    db: DbSession,
    current_user: CurrentUser,
    limit: int = Query(default=14, ge=1, le=60),
):
    """Return recent family observations and the latest mismatch signal for a patient."""
    if not _can_view_patient(db, patient_id, current_user):
        raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu patient observationlarini ko'rishga ruxsat yo'q")
    observations = list(
        db.scalars(
            select(FamilyObservation)
            .where(FamilyObservation.patient_id == patient_id)
            .order_by(FamilyObservation.date.desc(), FamilyObservation.created_at.desc())
            .limit(limit)
        ).all()
    )
    latest_date = observations[0].date if observations else None
    return {
        "data": {
            "observations": [serialize_observation(item) for item in observations],
            "mismatch": detect_signal_mismatch(db, patient_id, latest_date),
        }
    }
