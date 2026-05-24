"""Tests for clinical rule engine — signal persistence and doctor review integration."""
from models import SafetySignal
from services.clinical_rule_engine_service import _persist_signals, signals_from_medication_intelligence


def _mock_intelligence(interactions=None, contraindications=None):
    return {
        "potential_interactions": interactions or [],
        "contraindication_flags": contraindications or [],
        "schedule_advisor": {"time_blocks": [], "timing_gap_rules": []},
        "adherence_patterns": [],
    }


def test_persist_signals_creates_new(db, patient_user):
    intelligence = _mock_intelligence(interactions=[{
        "medications": ["Rifampicin", "Warfarin"],
        "issue": "CYP3A4 induction reduces warfarin efficacy",
        "severity": "urgent",
        "patient_action": "Shifokor bilan tasdiqlang",
        "doctor_question": None,
    }])
    from models.user import User
    signals = signals_from_medication_intelligence(patient_user, intelligence)
    stored = _persist_signals(db, signals, reconcile_patient_id=patient_user.id, reconcile_sources={"medication_interaction"})
    assert len(stored) == 1
    assert stored[0]["severity"] == "urgent"
    assert stored[0]["status"] == "active"


def test_persist_signals_resolves_stale(db, patient_user):
    """When a signal is no longer generated, it gets resolved."""
    # First: create a signal
    signal = SafetySignal(
        patient_id=patient_user.id,
        rule_code="medication_interaction:old_hash",
        source="medication_interaction",
        severity="caution",
        title="Old interaction",
        message="Old message",
        action="Old action",
        status="active",
    )
    db.add(signal)
    db.commit()

    # Second: persist with no signals — old one should be resolved
    _persist_signals(db, [], reconcile_patient_id=patient_user.id, reconcile_sources={"medication_interaction"})
    db.refresh(signal)
    assert signal.status == "resolved"


def test_persist_signals_does_not_resolve_reviewed(db, patient_user):
    """Signals already reviewed by doctor should NOT be auto-resolved by reconciliation."""
    signal = SafetySignal(
        patient_id=patient_user.id,
        rule_code="medication_interaction:reviewed_hash",
        source="medication_interaction",
        severity="caution",
        title="Reviewed interaction",
        message="Doctor already reviewed",
        action="Action",
        status="reviewed",  # Doctor already reviewed this
    )
    db.add(signal)
    db.commit()

    # Reconciliation should not touch reviewed signals
    _persist_signals(db, [], reconcile_patient_id=patient_user.id, reconcile_sources={"medication_interaction"})
    db.refresh(signal)
    assert signal.status == "reviewed"  # Unchanged


def test_persist_signals_does_not_resolve_dismissed(db, patient_user):
    """Dismissed signals should not be auto-resolved."""
    signal = SafetySignal(
        patient_id=patient_user.id,
        rule_code="medication_interaction:dismissed_hash",
        source="medication_interaction",
        severity="caution",
        title="Dismissed interaction",
        message="Doctor dismissed",
        action="Action",
        status="dismissed",
    )
    db.add(signal)
    db.commit()

    _persist_signals(db, [], reconcile_patient_id=patient_user.id, reconcile_sources={"medication_interaction"})
    db.refresh(signal)
    assert signal.status == "dismissed"  # Unchanged


def test_persist_signals_updates_existing_active(db, patient_user):
    """If same rule_code signal exists and is active, update its fields."""
    signal = SafetySignal(
        patient_id=patient_user.id,
        rule_code="medication_interaction:same_hash",
        source="medication_interaction",
        severity="review",
        title="Old title",
        message="Old message",
        action="Old action",
        status="active",
    )
    db.add(signal)
    db.commit()

    new_signals = [{
        "patient_id": patient_user.id,
        "rule_code": "medication_interaction:same_hash",
        "source": "medication_interaction",
        "severity": "urgent",
        "title": "Updated title",
        "message": "Updated message",
        "action": "Updated action",
        "related_data": {},
    }]
    stored = _persist_signals(db, new_signals, reconcile_patient_id=patient_user.id, reconcile_sources={"medication_interaction"})
    assert len(stored) == 1
    assert stored[0]["severity"] == "urgent"
    assert stored[0]["title"] == "Updated title"
