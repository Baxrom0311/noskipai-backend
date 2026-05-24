"""Tests for patient notification endpoints (GET, mark read, mark all read)."""
from datetime import datetime, timezone

from models.notification import Notification


def _create_notification(db, user_id, message="Test notification", is_read=False, ntype="doctor_review"):
    n = Notification(
        user_id=user_id,
        type=ntype,
        channel="in_app",
        message=message,
        is_read=is_read,
        sent_at=datetime.now(timezone.utc),
    )
    db.add(n)
    db.commit()
    db.refresh(n)
    return n


def test_get_notifications_empty(test_client, patient_token):
    resp = test_client.get("/users/me/notifications", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["notifications"] == []
    assert data["unread_count"] == 0


def test_get_notifications_returns_items(test_client, db, patient_user, patient_token):
    _create_notification(db, patient_user.id, "Shifokor dori dozasini tasdiqladi")
    _create_notification(db, patient_user.id, "Yangi xabar", is_read=True)
    resp = test_client.get("/users/me/notifications", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data["notifications"]) == 2
    assert data["unread_count"] == 1


def test_get_notifications_unread_only(test_client, db, patient_user, patient_token):
    _create_notification(db, patient_user.id, "Unread one")
    _create_notification(db, patient_user.id, "Read one", is_read=True)
    resp = test_client.get("/users/me/notifications?unread_only=true", headers={"Authorization": f"Bearer {patient_token}"})
    data = resp.json()["data"]
    assert len(data["notifications"]) == 1
    assert data["notifications"][0]["message"] == "Unread one"


def test_mark_notification_read(test_client, db, patient_user, patient_token):
    n = _create_notification(db, patient_user.id, "To be read")
    resp = test_client.put(f"/users/me/notifications/{n.id}/read", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 200
    assert resp.json()["data"]["is_read"] is True


def test_mark_notification_read_not_found(test_client, patient_token):
    resp = test_client.put("/users/me/notifications/9999/read", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 404


def test_mark_all_read(test_client, db, patient_user, patient_token):
    _create_notification(db, patient_user.id, "One")
    _create_notification(db, patient_user.id, "Two")
    resp = test_client.put("/users/me/notifications/read-all", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp.status_code == 200
    # Verify all are read
    resp2 = test_client.get("/users/me/notifications", headers={"Authorization": f"Bearer {patient_token}"})
    assert resp2.json()["data"]["unread_count"] == 0


def test_notifications_isolated_per_user(test_client, db, patient_user, doctor_user, patient_token, doctor_token):
    _create_notification(db, patient_user.id, "Patient notif")
    _create_notification(db, doctor_user.id, "Doctor notif")
    resp = test_client.get("/users/me/notifications", headers={"Authorization": f"Bearer {patient_token}"})
    data = resp.json()["data"]
    assert len(data["notifications"]) == 1
    assert data["notifications"][0]["message"] == "Patient notif"
