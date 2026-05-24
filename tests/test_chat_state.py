"""Tests for chat intent classification and state machine."""
from services.chat_support_service import (
    classify_treatment_barrier,
    is_adherence_review_intent,
    is_daily_guidance_intent,
    is_drug_knowledge_intent,
    is_log_taken_intent,
    is_log_missed_intent,
    is_medication_review_intent,
)
from services.conversation_state_service import (
    close_conversation_state,
    conversation_slots,
    get_active_conversation_state,
    update_conversation_state,
    upsert_conversation_state,
)


# --- Treatment barrier classification ---


def test_barrier_side_effect():
    assert classify_treatment_barrier("yon ta'sir bor, bosh og'riyapti") == "side_effect"


def test_barrier_fatigue():
    assert classify_treatment_barrier("juda charchadim, bezor bo'ldim") == "fatigue"


def test_barrier_money():
    assert classify_treatment_barrier("pul yetmayapti, dori qimmat") == "money"


def test_barrier_depression():
    assert classify_treatment_barrier("umidsiz bo'lyapman, depressiya") == "depression"


def test_barrier_stop_treatment_unknown():
    assert classify_treatment_barrier("davolanishni tashlamoqchiman") == "unknown"


def test_barrier_none_for_normal_message():
    assert classify_treatment_barrier("bugun ob-havo yaxshi") is None


def test_barrier_russian_side_effect():
    assert classify_treatment_barrier("у меня побочные эффекты, тошнота") == "side_effect"


def test_barrier_english_money():
    assert classify_treatment_barrier("I can't afford the medication, too expensive") == "money"


# --- Intent detection ---


def test_log_taken_intent():
    assert is_log_taken_intent("dorini ichdim") is True
    assert is_log_taken_intent("bugun ob-havo yaxshi") is False


def test_log_missed_intent():
    assert is_log_missed_intent("dorini ichmadim") is True
    assert is_log_missed_intent("bugun yaxshi") is False


def test_medication_review_intent():
    assert is_medication_review_intent("dorilarimni tekshir") is True
    assert is_medication_review_intent("salom") is False


def test_adherence_review_intent():
    assert is_adherence_review_intent("adherence ko'rsatkich") is True


def test_daily_guidance_intent():
    assert is_daily_guidance_intent("bugungi rejam nima") is True


def test_drug_knowledge_intent():
    assert is_drug_knowledge_intent("isoniazid haqida ma'lumot", "isoniazid") is True
    assert is_drug_knowledge_intent("salom", None) is False


# --- Conversation state DB lifecycle ---


def test_upsert_creates_new_state(db, patient_user):
    state = upsert_conversation_state(
        db, user_id=patient_user.id, intent="rescue", stage="ask_barrier",
        slots={"barrier": "side_effect"}, last_question="Nima bo'ldi?",
    )
    assert state.id is not None
    assert state.intent == "rescue"
    assert state.stage == "ask_barrier"
    assert state.status == "active"


def test_upsert_updates_existing_state(db, patient_user):
    upsert_conversation_state(db, user_id=patient_user.id, intent="rescue", stage="ask_barrier")
    state = upsert_conversation_state(db, user_id=patient_user.id, intent="rescue", stage="provide_plan")
    assert state.stage == "provide_plan"
    # Only one row per user
    active = get_active_conversation_state(db, patient_user.id)
    assert active.id == state.id


def test_update_conversation_state(db, patient_user):
    state = upsert_conversation_state(db, user_id=patient_user.id, intent="rescue", stage="ask_barrier")
    updated = update_conversation_state(db, state, stage="resolved", slots={"answer": "ok"})
    assert updated.stage == "resolved"
    assert conversation_slots(updated) == {"answer": "ok"}


def test_close_conversation_state(db, patient_user):
    state = upsert_conversation_state(db, user_id=patient_user.id, intent="rescue", stage="ask_barrier")
    close_conversation_state(db, state)
    assert state.status == "resolved"
    # No active state after close
    assert get_active_conversation_state(db, patient_user.id) is None


def test_get_active_returns_none_when_no_state(db, patient_user):
    assert get_active_conversation_state(db, patient_user.id) is None


# --- LLM fallback tests ---


def test_llm_fallback_chat_negative_intent():
    """When Gemini is disabled, fallback detects negative intent and responds safely."""
    from services.llm_service import GeminiService

    svc = GeminiService(api_key=None, model_name="gemini-2.0-flash")
    assert svc.enabled is False
    reply = svc.chat("system", "dorini ichgim kelmayapti, bezor bo'ldim", language="uz")
    assert "shifokor" in reply.lower()


def test_llm_fallback_side_effects():
    """Fallback side-effect detection works without Gemini."""
    from services.llm_service import GeminiService

    svc = GeminiService(api_key=None, model_name="gemini-2.0-flash")
    result = svc.detect_side_effects("bosh og'riyapti va ko'ngil ayniyapti", language="uz")
    assert result["is_side_effect"] is True
    assert len(result["symptoms"]) >= 1


def test_llm_fallback_risk_analysis():
    """Fallback risk analysis returns meaningful text."""
    from services.llm_service import GeminiService

    svc = GeminiService(api_key=None, model_name="gemini-2.0-flash")
    factors = [{"name": "low_adherence_7d", "weight": 30, "description": "Adherence 50%"}]
    result = svc.analyze_risk(factors, 55, "high", "uz")
    assert "high" in result
    assert "55" in result
