"""Tests for risk score calculation engine."""
from services.risk_service import compute_rule_based_score


def test_low_risk_healthy_patient():
    result = compute_rule_based_score(
        patient={"age": 30},
        adherence_rate_7d=95.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good", "good", "good"],
        side_effects_count_7d=0,
    )
    assert result["level"] == "low"
    assert result["score"] < 30


def test_high_risk_3_consecutive_missed():
    result = compute_rule_based_score(
        patient={"age": 40},
        adherence_rate_7d=50.0,
        consecutive_missed=3,
        medications_count=1,
        treatment_days=30,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    assert result["level"] in ("medium", "high", "critical")
    assert result["score"] >= 50
    factor_names = [f["name"] for f in result["factors"]]
    assert "consecutive_missed" in factor_names
    assert "low_adherence_7d" in factor_names


def test_negative_keywords_increase_score():
    result = compute_rule_based_score(
        patient={"age": 35},
        adherence_rate_7d=80.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=20,
        recent_chat_messages=["ichmoqchi emasman", "bezor bo'ldim"],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "negative_keywords" in factor_names
    assert result["score"] >= 20


def test_elderly_patient_factor():
    result = compute_rule_based_score(
        patient={"age": 65},
        adherence_rate_7d=90.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "elderly_patient" in factor_names


def test_complex_regimen_factor():
    result = compute_rule_based_score(
        patient={"age": 40},
        adherence_rate_7d=85.0,
        consecutive_missed=0,
        medications_count=4,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "complex_regimen" in factor_names


def test_side_effects_factor():
    result = compute_rule_based_score(
        patient={"age": 40},
        adherence_rate_7d=85.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=2,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "side_effects_reported" in factor_names


def test_negative_mood_streak():
    result = compute_rule_based_score(
        patient={"age": 40},
        adherence_rate_7d=85.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["sick", "tired", "sick"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "negative_mood_streak" in factor_names


def test_long_treatment_factor():
    result = compute_rule_based_score(
        patient={"age": 40},
        adherence_rate_7d=85.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=100,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "long_treatment" in factor_names


def test_score_capped_at_100():
    result = compute_rule_based_score(
        patient={"age": 70},
        adherence_rate_7d=20.0,
        consecutive_missed=5,
        medications_count=5,
        treatment_days=200,
        recent_chat_messages=["ichmoqchi emasman", "o'lmoqchiman"],
        recent_moods=["sick", "sick", "sick", "tired", "sick"],
        side_effects_count_7d=3,
    )
    assert result["score"] <= 100
    assert result["level"] == "critical"


def test_critical_threshold():
    result = compute_rule_based_score(
        patient={"age": 65},
        adherence_rate_7d=30.0,
        consecutive_missed=4,
        medications_count=4,
        treatment_days=100,
        recent_chat_messages=["bezor bo'ldim"],
        recent_moods=["sick", "sick", "sick"],
        side_effects_count_7d=2,
    )
    assert result["level"] == "critical"
    assert result["score"] >= 80


# --- Boundary value tests ---


def test_adherence_exactly_at_threshold_no_trigger():
    """adherence_rate_7d=70 should NOT trigger low_adherence (threshold is < 70)."""
    result = compute_rule_based_score(
        patient={"age": 30},
        adherence_rate_7d=70.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "low_adherence_7d" not in factor_names


def test_consecutive_missed_below_threshold():
    """consecutive_missed=2 should NOT trigger (threshold is >= 3)."""
    result = compute_rule_based_score(
        patient={"age": 30},
        adherence_rate_7d=90.0,
        consecutive_missed=2,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "consecutive_missed" not in factor_names


def test_age_below_elderly_threshold():
    """age=59 should NOT trigger elderly_patient (threshold is >= 60)."""
    result = compute_rule_based_score(
        patient={"age": 59},
        adherence_rate_7d=90.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    factor_names = [f["name"] for f in result["factors"]]
    assert "elderly_patient" not in factor_names


def test_level_boundary_30():
    """Score exactly 30 should be 'medium' (boundary: <30 is low)."""
    # low_adherence_7d = 30 points
    result = compute_rule_based_score(
        patient={"age": 30},
        adherence_rate_7d=60.0,
        consecutive_missed=0,
        medications_count=1,
        treatment_days=10,
        recent_chat_messages=[],
        recent_moods=["good"],
        side_effects_count_7d=0,
    )
    assert result["score"] == 30
    assert result["level"] == "medium"
