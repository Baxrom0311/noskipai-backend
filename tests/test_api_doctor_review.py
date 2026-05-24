"""API-level integration tests for doctor review workflow via FastAPI TestClient."""
from unittest.mock import patch

import pytest

from models import DoctorPatientAssignment, SafetySignal


@pytest.fixture(autouse=True)
def _disable_supervisor_mode():
    """Disable supervisor mode so assignment checks are enforced."""
    with patch("routers.doctor._supervisor_mode", return_value=False):
        yield


def _create_assignment(db, doctor_id, patient_id):
    assignment = DoctorPatientAssignment(doctor_id=doctor_id, patient_id=patient_id, is_active=True)
    db.add(assignment)
    db.commit()
    return assignment


def _create_signal(db, patient_id, *, rule_code="api:test_001", status="active"):
    signal = SafetySignal(
        patient_id=patient_id,
        rule_code=rule_code,
        source="medication_interaction",
        severity="caution",
        title="INH + RIF hepatotoxicity",
        message="Jigar funktsiyasini monitoring qiling",
        action="Shifokor bilan tasdiqlang",
        status=status,
    )
    db.add(signal)
    db.commit()
    db.refresh(signal)
    return signal


def test_doctor_inbox_returns_pending_signals(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    _create_signal(db, patient_user.id)

    resp = test_client.get("/doctor/inbox", headers={"Authorization": f"Bearer {doctor_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data) == 1
    assert data[0]["signal"]["status"] == "active"
    assert data[0]["patient"]["id"] == patient_user.id


def test_doctor_inbox_empty_when_no_signals(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)

    resp = test_client.get("/doctor/inbox", headers={"Authorization": f"Bearer {doctor_token}"})
    assert resp.status_code == 200
    assert resp.json()["data"] == []


def test_doctor_review_confirm_signal(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    resp = test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "confirm", "note": "Tasdiqlandi"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["review"]["action"] == "confirm"
    assert body["signal"]["status"] == "reviewed"
    assert body["signal"]["doctor_review_status"] == "confirmed"


def test_doctor_review_dismiss_signal(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    resp = test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "dismiss", "note": "Xavfsiz"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["signal"]["status"] == "dismissed"


def test_doctor_review_modify_signal(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    resp = test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "modify", "note": "Doza kamaytirish", "modified_action": "150mg ga kamaytiring"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["review"]["modified_action"] == "150mg ga kamaytiring"
    assert body["signal"]["status"] == "reviewed"


def test_doctor_review_request_info(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    resp = test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "request_info", "note": "Qo'shimcha ma'lumot kerak"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["signal"]["status"] == "pending_info"


def test_doctor_cannot_review_already_resolved(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id, status="reviewed")

    resp = test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "confirm"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 409


def test_doctor_cannot_review_unassigned_patient(test_client, db, doctor_user, patient_user, doctor_token):
    # No assignment created
    signal = _create_signal(db, patient_user.id)

    resp = test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "confirm"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 403


def test_patient_cannot_access_doctor_inbox(test_client, db, patient_user, patient_token):
    resp = test_client.get("/doctor/inbox", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 403


def test_doctor_reviews_history(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    # Create a review first
    test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "confirm", "note": "OK"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )

    resp = test_client.get("/doctor/reviews", headers={"Authorization": f"Bearer {doctor_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data) == 1
    assert data[0]["review"]["action"] == "confirm"


def test_doctor_reviews_for_signal(test_client, db, doctor_user, patient_user, doctor_token):
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    # First review: request_info
    test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "request_info", "note": "?"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    # Second review: confirm (signal is now pending_info, still reviewable)
    test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "confirm", "note": "OK"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )

    resp = test_client.get(f"/doctor/reviews/{signal.id}", headers={"Authorization": f"Bearer {doctor_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data) == 2


def test_doctor_signal_not_found(test_client, db, doctor_user, doctor_token):
    resp = test_client.post(
        "/doctor/review/9999",
        json={"action": "confirm"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 404


def test_patient_my_safety_signals_gating(test_client, db, doctor_user, patient_user, doctor_token, patient_token):
    """Patient sees signals but only gets doctor action after review."""
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    # Patient sees active signal without doctor action
    resp = test_client.get("/ai/my-safety-signals", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data) == 1
    assert data[0]["status"] == "active"
    assert data[0]["doctor_action"] is None
    assert data[0]["doctor_recommendation"] is None

    # Doctor reviews with modification
    test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "modify", "note": "Doza kamaytiring", "modified_action": "150mg"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )

    # Patient now sees doctor's recommendation
    resp = test_client.get("/ai/my-safety-signals", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data) == 1
    assert data[0]["status"] == "reviewed"
    assert data[0]["doctor_action"] == "modify"
    assert data[0]["doctor_recommendation"] == "150mg"
    assert data[0]["doctor_note"] == "Doza kamaytiring"


def test_doctor_review_modify_requires_modified_action(test_client, db, doctor_user, patient_user, doctor_token):
    """Modify action without modified_action should be rejected with 422."""
    _create_assignment(db, doctor_user.id, patient_user.id)
    signal = _create_signal(db, patient_user.id)

    resp = test_client.post(
        f"/doctor/review/{signal.id}",
        json={"action": "modify", "note": "Doza kamaytirish"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 422


def test_doctor_inbox_pagination(test_client, db, doctor_user, patient_user, doctor_token):
    """Inbox supports limit/offset pagination with total count."""
    _create_assignment(db, doctor_user.id, patient_user.id)
    for i in range(5):
        _create_signal(db, patient_user.id, rule_code=f"api:page_{i}")

    resp = test_client.get(
        "/doctor/inbox?limit=2&offset=0",
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["data"]) == 2
    assert body["pagination"]["total"] == 5
    assert body["pagination"]["limit"] == 2
    assert body["pagination"]["offset"] == 0

    # Page 2
    resp2 = test_client.get(
        "/doctor/inbox?limit=2&offset=2",
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp2.status_code == 200
    assert len(resp2.json()["data"]) == 2
    assert resp2.json()["pagination"]["offset"] == 2
