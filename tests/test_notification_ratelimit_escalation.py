"""Tests for patient notification, rate limiting, and escalation timeout."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from models import DoctorPatientAssignment, Notification, SafetySignal, User
from services.doctor_review_service import create_review
from services.escalation_timeout_service import check_escalation_timeouts
from services.rate_limiter import RateLimiter


# --- Patient Notification Tests ---


def test_patient_notified_on_doctor_review(db, doctor_user, patient_user):
    """When doctor reviews a signal, patient gets a notification."""
    db.add(DoctorPatientAssignment(doctor_id=doctor_user.id, patient_id=patient_user.id, is_active=True))
    signal = SafetySignal(
        patient_id=patient_user.id, rule_code="test:notify", source="test",
        severity="caution", title="Test signal", message="msg", action="act", status="active",
    )
    db.add(signal)
    db.commit()
    db.refresh(signal)

    create_review(db, signal=signal, doctor_id=doctor_user.id, action="confirm", note="OK", modified_action=None)

    notifications = db.query(Notification).filter(Notification.user_id == patient_user.id).all()
    assert len(notifications) >= 1
    assert any("tasdiqladi" in n.message for n in notifications)


def test_patient_telegram_notification_when_linked(db, doctor_user, patient_user):
    """Patient with telegram_id gets both in_app and telegram notifications."""
    patient_user.telegram_id = "123456"
    db.add(patient_user)
    db.add(DoctorPatientAssignment(doctor_id=doctor_user.id, patient_id=patient_user.id, is_active=True))
    signal = SafetySignal(
        patient_id=patient_user.id, rule_code="test:tg", source="test",
        severity="urgent", title="Urgent signal", message="msg", action="act", status="active",
    )
    db.add(signal)
    db.commit()
    db.refresh(signal)

    create_review(db, signal=signal, doctor_id=doctor_user.id, action="modify", note="Doza", modified_action="100mg")

    notifications = db.query(Notification).filter(Notification.user_id == patient_user.id).all()
    channels = {n.channel for n in notifications}
    assert "in_app" in channels
    assert "telegram" in channels


def test_patient_notification_russian_language(db, doctor_user, patient_user):
    """Russian-speaking patient gets notification in Russian."""
    patient_user.language = "ru"
    db.add(patient_user)
    db.add(DoctorPatientAssignment(doctor_id=doctor_user.id, patient_id=patient_user.id, is_active=True))
    signal = SafetySignal(
        patient_id=patient_user.id, rule_code="test:ru", source="test",
        severity="caution", title="Тест", message="msg", action="act", status="active",
    )
    db.add(signal)
    db.commit()
    db.refresh(signal)

    create_review(db, signal=signal, doctor_id=doctor_user.id, action="dismiss", note="Safe", modified_action=None)

    notifications = db.query(Notification).filter(Notification.user_id == patient_user.id).all()
    assert any("врач" in n.message for n in notifications)


# --- Rate Limiter Tests ---


def test_rate_limiter_allows_under_limit():
    limiter = RateLimiter(max_requests=5, window_seconds=60)
    for _ in range(5):
        limiter.check(key=1)  # Should not raise


def test_rate_limiter_blocks_over_limit():
    from fastapi import HTTPException
    limiter = RateLimiter(max_requests=3, window_seconds=60)
    for _ in range(3):
        limiter.check(key=1)
    with pytest.raises(HTTPException) as exc_info:
        limiter.check(key=1)
    assert exc_info.value.status_code == 429


def test_rate_limiter_per_user_isolation():
    limiter = RateLimiter(max_requests=2, window_seconds=60)
    limiter.check(key=1)
    limiter.check(key=1)
    # User 2 should still be allowed
    limiter.check(key=2)


def test_rate_limiter_string_keys_for_phone_and_ip():
    from fastapi import HTTPException

    # login_phone_limiter/login_ip_limiter key by phone number / IP strings,
    # not just integer user ids -- make sure that contract actually holds.
    limiter = RateLimiter(max_requests=2, window_seconds=60)
    limiter.check(key="+998901111111")
    limiter.check(key="+998901111111")
    with pytest.raises(HTTPException) as exc_info:
        limiter.check(key="+998901111111")
    assert exc_info.value.status_code == 429
    # A different phone number is a separate bucket
    limiter.check(key="+998902222222")


# --- Escalation Timeout Tests ---


def test_escalation_timeout_escalates_overdue_critical(db, doctor_user, patient_user):
    """Critical signal older than 2 hours gets escalated."""
    db.add(DoctorPatientAssignment(doctor_id=doctor_user.id, patient_id=patient_user.id, is_active=True))
    signal = SafetySignal(
        patient_id=patient_user.id, rule_code="test:esc", source="test",
        severity="critical", title="Critical signal", message="msg", action="act", status="active",
        created_at=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    db.add(signal)
    db.commit()

    escalated = check_escalation_timeouts(db)
    assert escalated == 1

    db.refresh(signal)
    assert signal.status == "escalated"

    doctor_notifs = db.query(Notification).filter(
        Notification.user_id == doctor_user.id, Notification.type == "escalation_timeout"
    ).all()
    assert len(doctor_notifs) >= 1


def test_escalation_timeout_ignores_recent_signals(db, patient_user):
    """Recent signal should not be escalated."""
    signal = SafetySignal(
        patient_id=patient_user.id, rule_code="test:recent", source="test",
        severity="critical", title="New signal", message="msg", action="act", status="active",
        created_at=datetime.now(timezone.utc) - timedelta(minutes=30),
    )
    db.add(signal)
    db.commit()

    escalated = check_escalation_timeouts(db)
    assert escalated == 0


def test_escalation_timeout_ignores_reviewed_signals(db, patient_user):
    """Already reviewed signals should not be escalated."""
    signal = SafetySignal(
        patient_id=patient_user.id, rule_code="test:reviewed", source="test",
        severity="critical", title="Old reviewed", message="msg", action="act", status="reviewed",
        created_at=datetime.now(timezone.utc) - timedelta(hours=10),
    )
    db.add(signal)
    db.commit()

    escalated = check_escalation_timeouts(db)
    assert escalated == 0


# --- Platform Impact Analytics Test ---


def test_platform_impact_endpoint(test_client, db, doctor_user, patient_user, doctor_token):
    """Platform impact metrics endpoint returns aggregate AI stats."""
    from models import DoctorPatientAssignment
    db.add(DoctorPatientAssignment(doctor_id=doctor_user.id, patient_id=patient_user.id, is_active=True))
    db.commit()

    resp = test_client.get("/analytics/platform/impact", headers={"Authorization": f"Bearer {doctor_token}"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "patients" in data
    assert "ai_conversations" in data
    assert "safety_signals_detected" in data
    assert "adherence_rate_percent" in data
    assert data["patients"] >= 0
