"""Tests for medication safety rules — interaction detection and duplicate checks."""
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.medication_intelligence_service import _curated_pair_flag, _canonical_name, _duplicate_active_ingredients


def _med(name: str, times: str = "08:00"):
    """Create a mock Medication object for testing."""
    m = MagicMock()
    m.id = 1
    m.name = name
    m.dosage = "500mg"
    m.times = times
    m.is_active = True
    return m


# --- Interaction detection ---


def test_rifampicin_warfarin_interaction():
    left = _med("Rifampicin")
    right = _med("Warfarin")
    flag = _curated_pair_flag(left, _canonical_name("Rifampicin"), right, _canonical_name("Warfarin"))
    assert flag is not None
    assert flag["severity"] == "urgent"
    assert "warfarin" in flag["issue"].lower() or "qon suyultiruvchi" in flag["issue"].lower()


def test_rifampicin_isoniazid_interaction():
    left = _med("Rifampicin")
    right = _med("Isoniazid")
    flag = _curated_pair_flag(left, _canonical_name("Rifampicin"), right, _canonical_name("Isoniazid"))
    assert flag is not None
    assert flag["severity"] == "review"
    assert "jigar" in flag["issue"].lower()


def test_simvastatin_clarithromycin_interaction():
    left = _med("Simvastatin")
    right = _med("Clarithromycin")
    flag = _curated_pair_flag(left, _canonical_name("Simvastatin"), right, _canonical_name("Clarithromycin"))
    assert flag is not None
    assert flag["severity"] == "urgent"


def test_no_interaction_safe_pair():
    left = _med("Paracetamol")
    right = _med("Vitamin D")
    flag = _curated_pair_flag(left, _canonical_name("Paracetamol"), right, _canonical_name("Vitamin D"))
    assert flag is None


def test_metformin_insulin_interaction():
    left = _med("Metformin")
    right = _med("Insulin")
    flag = _curated_pair_flag(left, _canonical_name("Metformin"), right, _canonical_name("Insulin"))
    assert flag is not None
    assert flag["severity"] == "review"


def test_ibuprofen_warfarin_no_direct_pair_flag():
    """Ibuprofen+warfarin is not in curated pair rules (caught by aspirin rule only for aspirin)."""
    left = _med("Ibuprofen")
    right = _med("Warfarin")
    flag = _curated_pair_flag(left, _canonical_name("Ibuprofen"), right, _canonical_name("Warfarin"))
    # This specific pair is not in curated rules — would be caught by ingredient-level checks
    assert flag is None


def test_aspirin_warfarin_interaction():
    left = _med("Aspirin")
    right = _med("Warfarin")
    flag = _curated_pair_flag(left, _canonical_name("Aspirin"), right, _canonical_name("Warfarin"))
    assert flag is not None
    assert flag["severity"] == "caution"


# --- Duplicate detection ---


def test_duplicate_detection_same_name():
    names = [(_med("Isoniazid"), "isoniazid"), (_med("Isoniazid 300mg"), "isoniazid 300mg")]
    groups = _duplicate_active_ingredients(names)
    assert len(groups) >= 1
    assert "Isoniazid" in groups[0] and "Isoniazid 300mg" in groups[0]


def test_canonical_name_normalization():
    assert _canonical_name("Rifampicin 300mg") == "rifampicin 300mg"
    assert _canonical_name("ISONIAZID") == "isoniazid"


# --- Evidence card builder ---


def test_evidence_cards_from_knowledge():
    from services.chat_support_service import _build_evidence_cards

    knowledge = {
        "drug_name": "Isoniazid",
        "source": "rxnorm",
        "patient_summary": "Isoniazid — TB davolash uchun asosiy dori.",
        "warnings": ["Hepatotoxicity risk with alcohol"],
        "openfda_url": "https://api.fda.gov/drug/label.json",
    }
    cards = _build_evidence_cards(knowledge=knowledge)
    assert len(cards) >= 1
    assert cards[0]["source"] == "rxnorm"
    assert cards[0]["title"] == "Isoniazid"
    assert "TB" in cards[0]["snippet"]


def test_evidence_cards_from_intelligence():
    from services.chat_support_service import _build_evidence_cards

    intelligence = {
        "potential_interactions": [
            {"medications": ["Rifampicin", "Warfarin"], "issue": "Muhim interaction", "severity": "urgent"}
        ],
        "contraindication_flags": [
            {"medication_name": "Methotrexate", "issue": "Buyrak yetishmovchiligi", "severity": "caution"}
        ],
    }
    cards = _build_evidence_cards(intelligence=intelligence)
    assert len(cards) >= 2
    assert any("Rifampicin" in c["title"] for c in cards)


def test_classify_safety_level():
    from services.chat_support_service import _classify_safety_level

    assert _classify_safety_level(risk_flag=False) == "safe"
    assert _classify_safety_level(risk_flag=True) == "caution"
    assert _classify_safety_level(knowledge={"warnings": ["Hepatotoxicity fatal risk"]}) == "critical"
    assert _classify_safety_level(knowledge={"warnings": ["Minor GI upset"]}) == "warning"
    assert _classify_safety_level(intelligence={"potential_interactions": [{"severity": "urgent"}]}) == "critical"
