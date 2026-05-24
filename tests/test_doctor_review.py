"""Tests for doctor review workflow."""
from models import SafetySignal
from services.doctor_review_service import (
    create_review,
    get_doctor_reviews,
    get_pending_signals,
    get_reviews_for_signal,
)


def _make_signal(db, patient_id, *, severity="caution", sig_status="active", rule_code="test:signal_001"):
    signal = SafetySignal(
        patient_id=patient_id,
        rule_code=rule_code,
        source="medication_interaction",
        severity=severity,
        title="Test interaction",
        message="INH + RIF hepatotoxicity risk",
        action="Shifokor bilan tasdiqlang",
        status=sig_status,
    )
    db.add(signal)
    db.commit()
    db.refresh(signal)
    return signal


def test_create_review_confirm(db, doctor_user, patient_user):
    signal = _make_signal(db, patient_user.id)
    review = create_review(
        db, signal=signal, doctor_id=doctor_user.id, action="confirm", note="Tasdiqlandi", modified_action=None
    )
    assert review.id is not None
    assert review.action == "confirm"
    assert review.note == "Tasdiqlandi"
    db.refresh(signal)
    assert signal.status == "reviewed"


def test_create_review_dismiss(db, doctor_user, patient_user):
    signal = _make_signal(db, patient_user.id)
    create_review(db, signal=signal, doctor_id=doctor_user.id, action="dismiss", note="Xavfsiz", modified_action=None)
    db.refresh(signal)
    assert signal.status == "dismissed"


def test_create_review_modify(db, doctor_user, patient_user):
    signal = _make_signal(db, patient_user.id)
    review = create_review(
        db, signal=signal, doctor_id=doctor_user.id, action="modify", note="Doza kamaytirish", modified_action="150mg"
    )
    assert review.modified_action == "150mg"
    db.refresh(signal)
    assert signal.status == "reviewed"


def test_create_review_request_info(db, doctor_user, patient_user):
    signal = _make_signal(db, patient_user.id)
    create_review(db, signal=signal, doctor_id=doctor_user.id, action="request_info", note="Info kerak", modified_action=None)
    db.refresh(signal)
    assert signal.status == "pending_info"


def test_cannot_review_resolved_signal(db, doctor_user, patient_user):
    signal = _make_signal(db, patient_user.id, sig_status="reviewed")
    try:
        create_review(db, signal=signal, doctor_id=doctor_user.id, action="confirm", note=None, modified_action=None)
        assert False, "Should have raised"
    except ValueError as e:
        assert "SIGNAL_ALREADY_RESOLVED" in str(e)


def test_get_pending_signals_filters(db, doctor_user, patient_user):
    _make_signal(db, patient_user.id, rule_code="test:active")
    _make_signal(db, patient_user.id, sig_status="reviewed", rule_code="test:reviewed")
    pending = get_pending_signals(db, [patient_user.id])
    assert len(pending) == 1
    assert pending[0].status == "active"


def test_get_pending_signals_includes_pending_info(db, doctor_user, patient_user):
    _make_signal(db, patient_user.id, sig_status="pending_info")
    assert len(get_pending_signals(db, [patient_user.id])) == 1


def test_get_pending_signals_empty(db, patient_user):
    assert get_pending_signals(db, [patient_user.id]) == []


def test_get_pending_signals_empty_ids(db, patient_user):
    _make_signal(db, patient_user.id)
    assert get_pending_signals(db, []) == []
    assert get_pending_signals(db, [9999]) == []


def test_get_doctor_reviews_history(db, doctor_user, patient_user):
    s1 = _make_signal(db, patient_user.id, rule_code="test:h1")
    create_review(db, signal=s1, doctor_id=doctor_user.id, action="confirm", note=None, modified_action=None)
    s2 = _make_signal(db, patient_user.id, rule_code="test:h2")
    create_review(db, signal=s2, doctor_id=doctor_user.id, action="dismiss", note="OK", modified_action=None)
    assert len(get_doctor_reviews(db, doctor_user.id)) == 2


def test_get_reviews_for_signal(db, doctor_user, patient_user):
    signal = _make_signal(db, patient_user.id)
    create_review(db, signal=signal, doctor_id=doctor_user.id, action="request_info", note="?", modified_action=None)
    db.refresh(signal)
    create_review(db, signal=signal, doctor_id=doctor_user.id, action="confirm", note="OK", modified_action=None)
    reviews = get_reviews_for_signal(db, signal.id)
    assert len(reviews) == 2
    assert reviews[0].action == "confirm"
    assert reviews[1].action == "request_info"
