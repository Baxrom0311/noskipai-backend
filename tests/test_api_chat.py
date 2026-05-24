"""API-level tests for /ai/chat, /ai/medication-safety-check, and Gemini failure handling."""
from datetime import date
from unittest.mock import patch, MagicMock

import pytest

from models import Medication


@pytest.fixture()
def patient_with_meds(db, patient_user):
    """Patient with two medications that have a known interaction."""
    med1 = Medication(
        patient_id=patient_user.id,
        name="Rifampicin",
        dosage="600mg",
        frequency="1x daily",
        times='["08:00"]',
        start_date=date.today(),
        is_active=True,
    )
    med2 = Medication(
        patient_id=patient_user.id,
        name="Isoniazid",
        dosage="300mg",
        frequency="1x daily",
        times='["08:00"]',
        start_date=date.today(),
        is_active=True,
    )
    db.add_all([med1, med2])
    db.commit()
    return patient_user


# --- Chat endpoint structured response ---


def test_chat_returns_structured_response(test_client, db, patient_with_meds, patient_token):
    """Chat endpoint returns reply, evidence_cards, safety_level, intent, suggested_actions."""
    with patch("services.chat_support_service.get_llm_service") as mock_llm:
        svc = MagicMock()
        svc.enabled = False
        svc.chat.return_value = "Salom! Sizga qanday yordam bera olaman?"
        svc.detect_side_effects.return_value = {"is_side_effect": False, "symptoms": [], "needs_doctor": False}
        mock_llm.return_value = svc

        resp = test_client.post(
            "/ai/chat",
            json={"message": "salom"},
            headers={"Authorization": f"Bearer {patient_token}"},
        )

    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "reply" in data
    assert "evidence_cards" in data
    assert "safety_level" in data
    assert "intent" in data
    assert isinstance(data["evidence_cards"], list)
    assert data["safety_level"] in ("safe", "caution", "warning", "critical")


def test_chat_drug_knowledge_returns_evidence_cards(test_client, db, patient_with_meds, patient_token):
    """When user asks about a drug, response includes evidence cards from drug knowledge."""
    resp = test_client.post(
        "/ai/chat",
        json={"message": "Isoniazid haqida ma'lumot ber"},
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["intent"] == "drug_knowledge"
    assert len(data["evidence_cards"]) >= 1
    # Source can be the full provenance string from drug knowledge service
    assert data["evidence_cards"][0]["source"] is not None


def test_chat_crisis_detection(test_client, db, patient_with_meds, patient_token):
    """Crisis message triggers urgent response with risk_flag."""
    resp = test_client.post(
        "/ai/chat",
        json={"message": "o'zimni o'ldirish haqida o'ylayapman"},
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["risk_flag"] is True
    assert data.get("requires_urgent_help") is True


def test_chat_gemini_failure_graceful(test_client, db, patient_with_meds, patient_token):
    """When Gemini API fails, chat still returns a meaningful fallback response."""
    with patch("services.chat_support_service.get_llm_service") as mock_llm:
        svc = MagicMock()
        svc.enabled = False
        # Simulate fallback behavior (LLM disabled returns canned response)
        svc.chat.return_value = "Hozir AI xizmati mavjud emas. Shifokor bilan bog'laning."
        svc.detect_side_effects.return_value = {"is_side_effect": False, "symptoms": [], "needs_doctor": False}
        mock_llm.return_value = svc

        resp = test_client.post(
            "/ai/chat",
            json={"message": "bugun o'zimni yaxshi his qilyapman"},
            headers={"Authorization": f"Bearer {patient_token}"},
        )

    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "reply" in data
    assert len(data["reply"]) > 0


def test_chat_empty_message_rejected(test_client, db, patient_with_meds, patient_token):
    """Empty message is rejected with 422."""
    resp = test_client.post(
        "/ai/chat",
        json={"message": ""},
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert resp.status_code == 422


def test_chat_unauthorized(test_client, db):
    """Chat without token returns 401/403."""
    resp = test_client.post("/ai/chat", json={"message": "salom"})
    assert resp.status_code in (401, 403)


def test_chat_doctor_cannot_use_patient_chat(test_client, db, doctor_user, doctor_token):
    """Doctor role cannot access patient chat endpoint."""
    resp = test_client.post(
        "/ai/chat",
        json={"message": "salom"},
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert resp.status_code == 403


# --- Medication safety check endpoint ---


def test_medication_safety_check_detects_interaction(test_client, db, patient_with_meds, patient_token):
    """Adding warfarin when patient takes rifampicin should flag interaction."""
    resp = test_client.post(
        "/ai/medication-safety-check",
        json={
            "name": "Warfarin",
            "dosage": "5mg",
            "frequency": "1x daily",
            "times": ["20:00"],
        },
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data.get("review_required") is True
    interactions = data.get("potential_interactions") or []
    assert len(interactions) >= 1
    # Should mention rifampicin-warfarin
    all_meds = []
    for i in interactions:
        all_meds.extend(m.lower() for m in (i.get("medications") or []))
    assert "rifampicin" in all_meds or "warfarin" in all_meds


def test_medication_safety_check_safe_medication(test_client, db, patient_with_meds, patient_token):
    """Adding a safe medication (vitamin D) should not flag interaction."""
    resp = test_client.post(
        "/ai/medication-safety-check",
        json={
            "name": "Vitamin D",
            "dosage": "1000IU",
            "frequency": "1x daily",
            "times": ["09:00"],
        },
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    # Vitamin D should not trigger urgent interactions
    interactions = data.get("potential_interactions") or []
    urgent = [i for i in interactions if i.get("severity") == "urgent"]
    assert len(urgent) == 0


def test_medication_safety_check_invalid_time_format(test_client, db, patient_with_meds, patient_token):
    """Invalid time format should be rejected."""
    resp = test_client.post(
        "/ai/medication-safety-check",
        json={
            "name": "Aspirin",
            "dosage": "100mg",
            "times": ["25:00"],
        },
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert resp.status_code == 422


# --- Patient safety signals endpoint ---


def test_my_safety_signals_empty(test_client, db, patient_with_meds, patient_token):
    """Patient with no signals gets empty list."""
    resp = test_client.get(
        "/ai/my-safety-signals",
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert resp.status_code == 200
    assert resp.json()["data"] == []
