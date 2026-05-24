"""Integration tests: full patient flow and doctor review flow."""
from datetime import date, datetime, timezone

from models import DoctorReview, Medication, SafetySignal, User
from services.adherence_service import upsert_adherence_log, compute_adherence_rate
from services.auth_service import hash_password
from services.doctor_review_service import create_review, get_pending_signals
from services.risk_service import compute_rule_based_score


def test_full_patient_flow(db):
    """Register → add med → log dose → check adherence → risk assessment."""
    # 1. Register patient
    patient = User(
        full_name="Integration Patient",
        phone="+998900000001",
        password_hash=hash_password("test123"),
        role="patient",
        language="uz",
    )
    db.add(patient)
    db.commit()
    db.refresh(patient)
    assert patient.id is not None

    # 2. Add medication
    med = Medication(
        patient_id=patient.id,
        name="Isoniazid",
        dosage="300mg",
        frequency="1x daily",
        times='["08:00"]',
        start_date=date.today(),
        is_active=True,
    )
    db.add(med)
    db.commit()
    db.refresh(med)
    assert med.id is not None

    # 3. Log dose
    now = datetime.now(timezone.utc)
    log = upsert_adherence_log(
        db, patient_id=patient.id, medication_id=med.id,
        scheduled_time=now, taken_at=now, status="taken",
    )
    assert log.status == "taken"

    # 4. Check adherence
    rate = compute_adherence_rate(db, patient.id, 7)
    assert rate >= 0  # At least computable

    # 5. Risk assessment (rule-based) — with actual adherence rate
    result = compute_rule_based_score(
        patient={"age": 40, "id": patient.id},
        adherence_rate_7d=rate,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=1,
        recent_chat_messages=[],
        recent_moods=[],
        side_effects_count_7d=0,
    )
    assert result["level"] in ("low", "medium")  # depends on adherence calc
    assert result["score"] <= 100


def test_doctor_review_flow(db):
    """Safety signal created → doctor sees in inbox → confirms → patient sees result."""
    # Setup
    patient = User(
        full_name="Review Patient",
        phone="+998900000002",
        password_hash=hash_password("test123"),
        role="patient",
        language="uz",
    )
    doctor = User(
        full_name="Dr. Review",
        phone="+998900000003",
        password_hash=hash_password("test123"),
        role="doctor",
        language="uz",
    )
    db.add_all([patient, doctor])
    db.commit()
    db.refresh(patient)
    db.refresh(doctor)

    # 1. Create safety signal (simulating AI detection)
    signal = SafetySignal(
        patient_id=patient.id,
        rule_code="integration:test_001",
        source="medication_interaction",
        severity="caution",
        title="INH + RIF hepatotoxicity",
        message="Jigar funktsiyasini monitoring qiling",
        action="Shifokor bilan tasdiqlang",
        status="active",
    )
    db.add(signal)
    db.commit()
    db.refresh(signal)

    # 2. Doctor sees pending signals
    pending = get_pending_signals(db, [patient.id])
    assert len(pending) == 1
    assert pending[0].id == signal.id

    # 3. Doctor confirms
    review = create_review(
        db,
        signal=signal,
        doctor_id=doctor.id,
        action="confirm",
        note="Monitoring davom etsin",
        modified_action=None,
    )
    assert review.action == "confirm"

    # 4. Signal status updated
    db.refresh(signal)
    assert signal.status == "reviewed"
    assert signal.doctor_review_status == "confirmed"

    # 5. No more pending signals
    pending_after = get_pending_signals(db, [patient.id])
    assert len(pending_after) == 0


def test_patient_gating_only_sees_reviewed_actions(db):
    """Patient should only see doctor's recommendation after signal is reviewed."""
    patient = User(
        full_name="Gating Patient",
        phone="+998900000010",
        password_hash=hash_password("test123"),
        role="patient",
        language="uz",
    )
    doctor = User(
        full_name="Dr. Gating",
        phone="+998900000011",
        password_hash=hash_password("test123"),
        role="doctor",
        language="uz",
    )
    db.add_all([patient, doctor])
    db.commit()
    db.refresh(patient)
    db.refresh(doctor)

    # Create active signal
    signal = SafetySignal(
        patient_id=patient.id,
        rule_code="gating:test_001",
        source="medication_interaction",
        severity="urgent",
        title="Rifampicin + Warfarin",
        message="Xavfli interaction",
        action="Shifokor bilan tasdiqlang",
        status="active",
    )
    db.add(signal)
    db.commit()
    db.refresh(signal)

    # Before review: patient sees signal but no doctor action
    assert signal.status == "active"
    assert signal.doctor_review_status == "pending"

    # Doctor modifies with recommendation
    review = create_review(
        db,
        signal=signal,
        doctor_id=doctor.id,
        action="modify",
        note="Warfarin dozasini kamaytiring",
        modified_action="Warfarin 2.5mg ga o'zgartiring",
    )
    db.refresh(signal)

    # After review: patient can see doctor's recommendation
    assert signal.status == "reviewed"
    assert signal.doctor_review_status == "modified"
    assert review.modified_action == "Warfarin 2.5mg ga o'zgartiring"

    # Verify the review is retrievable
    from services.doctor_review_service import get_reviews_for_signal
    reviews = get_reviews_for_signal(db, signal.id)
    assert len(reviews) == 1
    assert reviews[0].modified_action == "Warfarin 2.5mg ga o'zgartiring"


def test_soap_note_includes_safety_signals(db):
    """SOAP note should include active safety signals in objective section."""
    patient = User(
        full_name="SOAP Patient",
        phone="+998900000020",
        password_hash=hash_password("test123"),
        role="patient",
        language="uz",
    )
    db.add(patient)
    db.commit()
    db.refresh(patient)

    # Add medication
    med = Medication(
        patient_id=patient.id,
        name="Rifampicin",
        dosage="600mg",
        frequency="1x daily",
        times='["08:00"]',
        start_date=date.today(),
        is_active=True,
    )
    db.add(med)

    # Add safety signal
    signal = SafetySignal(
        patient_id=patient.id,
        rule_code="soap_test:hepatotox",
        source="medication_interaction",
        severity="caution",
        title="Hepatotoxicity risk",
        message="INH + RIF jigar monitoring kerak",
        action="LFT tekshiring",
        status="active",
    )
    db.add(signal)
    db.commit()

    from services.clinical_insight_service import build_soap_note
    note = build_soap_note(db, patient)
    assert "Hepatotoxicity risk" in note["objective"] or "safety" in note["objective"].lower()
    assert note["patient_id"] == patient.id


def test_evidence_cards_in_chat_response(db):
    """Chat response for drug knowledge should include evidence_cards."""
    from services.chat_support_service import _build_evidence_cards

    knowledge = {
        "drug_name": "Isoniazid",
        "source": "rxnorm",
        "patient_summary": "Isoniazid TB davolashda ishlatiladi.",
        "warnings": ["Hepatotoxicity risk with alcohol"],
        "openfda_url": "https://api.fda.gov/drug/label.json",
    }
    cards = _build_evidence_cards(knowledge=knowledge)
    assert len(cards) >= 1
    assert cards[0]["source"] == "rxnorm"
    assert "Isoniazid" in cards[0]["title"]
    assert cards[0]["confidence"] >= 0.8
    # Warning card
    warning_cards = [c for c in cards if c["source"] == "openfda"]
    assert len(warning_cards) >= 1
    assert "Hepatotoxicity" in warning_cards[0]["snippet"]
