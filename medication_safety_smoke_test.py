from __future__ import annotations

import sys
from types import SimpleNamespace

from services.drug_knowledge_service import get_drug_knowledge, search_drugs
from services.medication_intelligence_service import (
    _active_ingredient_exposure_flags,
    _canonical_name,
    _contextual_safety_flags,
    _curated_pair_flag,
)


class FakeMedication(SimpleNamespace):
    pass


def fake_medication(id_: int, name: str, *, disease: str | None = None, dosage: str = "500mg") -> FakeMedication:
    return FakeMedication(
        id=id_,
        patient_id=1,
        name=name,
        dosage=dosage,
        frequency="1 mahal / kun",
        times='["08:00"]',
        disease=disease,
        instructions=None,
    )


def assert_true(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def first_search_name(query: str) -> str:
    results = search_drugs(query, limit=3)["results"]
    assert_true(bool(results), f"No search result for {query!r}")
    return str(results[0]["name"] or "").lower()


def test_fuzzy_drug_search() -> None:
    cases = {
        "parasetmol": "acetaminophen",
        "парацитамол": "acetaminophen",
        "нурофн": "ibuprofen",
        "амаксиклав": "amoxicillin",
        "конкр": "bisoprolol",
        "цефтриаксон": "ceftriaxone",
        "ношпа": "drotaverine",
        "розувастатн": "rosuvastatin",
        "терафлю": "teraflu",
        "цитрамон": "citramon",
    }
    for query, expected in cases.items():
        actual = first_search_name(query)
        assert_true(expected in actual, f"{query!r}: expected {expected!r}, got {actual!r}")


def test_drug_knowledge_local_cards() -> None:
    cases = {
        "анальгин": "verify_short_course",
        "цефтриаксон": "clinician_administered",
        "ношпа": "verify",
        "конкор": "consistent_time",
        "терафлю": "check_hidden_acetaminophen",
        "цитрамон": "check_hidden_acetaminophen_aspirin",
    }
    for query, expected_timing in cases.items():
        knowledge = get_drug_knowledge(query, "500mg", include_label=False)
        actual = knowledge["administration_review"]["meal_timing"]
        assert_true(actual == expected_timing, f"{query!r}: expected timing {expected_timing!r}, got {actual!r}")

    teraflu = get_drug_knowledge("терафлю", "1 paket", include_label=False)
    teraflu_ingredients = {item["name"] for item in teraflu["ingredients"]}
    assert_true("acetaminophen" in teraflu_ingredients, f"Expected Teraflu to expose hidden acetaminophen, got {teraflu_ingredients}")


def test_contextual_safety_flags() -> None:
    ceftriaxone = fake_medication(-1, "Ceftriaxone")
    flags = _contextual_safety_flags(
        SimpleNamespace(id=1, age=30, gender="female"),
        [ceftriaxone],
        [{"id": -1, "rxnorm_name": "ceftriaxone", "ingredients": [{"name": "ceftriaxone"}]}],
        {
            "allergies": ["penicillin"],
            "kidney_disease": False,
            "liver_disease": False,
            "pregnancy_status": "unknown",
            "alcohol_use": "unknown",
            "conditions": [],
        },
    )
    assert_true(len(flags) == 1, f"Expected one ceftriaxone allergy flag, got {len(flags)}")
    assert_true(flags[0]["severity"] == "urgent", f"Expected urgent ceftriaxone allergy flag, got {flags[0]}")

    noshpa = fake_medication(1, "No-shpa")
    enalapril = fake_medication(2, "Enalapril", disease="gipertoniya")
    flags = _contextual_safety_flags(
        SimpleNamespace(id=1, age=45, gender="male"),
        [noshpa, enalapril],
        [
            {"id": 1, "rxnorm_name": "drotaverine", "ingredients": [{"name": "drotaverine"}]},
            {"id": 2, "rxnorm_name": "enalapril", "ingredients": [{"name": "enalapril"}]},
        ],
        {
            "allergies": [],
            "kidney_disease": False,
            "liver_disease": False,
            "pregnancy_status": "not_applicable",
            "alcohol_use": "unknown",
            "conditions": ["hypertension"],
        },
    )
    assert_true(any(flag["medication_name"] == "No-shpa" for flag in flags), "Expected No-shpa blood-pressure context flag")

    teraflu = fake_medication(3, "Teraflu", disease="shamollash")
    flags = _contextual_safety_flags(
        SimpleNamespace(id=1, age=55, gender="male"),
        [teraflu],
        [
            {
                "id": 3,
                "rxnorm_name": "teraflu",
                "ingredients": [{"name": "acetaminophen"}, {"name": "phenylephrine"}, {"name": "pheniramine"}],
            }
        ],
        {
            "allergies": [],
            "kidney_disease": False,
            "liver_disease": False,
            "pregnancy_status": "not_applicable",
            "alcohol_use": "unknown",
            "conditions": ["hypertension"],
        },
    )
    assert_true(any("decongestant" in flag["issue"] for flag in flags), "Expected Teraflu decongestant + hypertension flag")


def test_hidden_ingredient_duplicates() -> None:
    flags, covered = _active_ingredient_exposure_flags(
        [
            {
                "name": "Paratsetamol",
                "ingredients": [{"name": "acetaminophen"}],
                "daily_dose_review": {"estimated_daily_amount_mg": 1000},
                "dosage": "500mg",
                "doses_per_day": 2,
            },
            {
                "name": "Teraflu",
                "ingredients": [{"name": "acetaminophen"}, {"name": "phenylephrine"}],
                "daily_dose_review": {"estimated_daily_amount_mg": None},
                "dosage": "1 paket",
                "doses_per_day": 1,
            },
        ]
    )
    assert_true("acetaminophen" in covered, f"Expected acetaminophen duplicate coverage, got {covered}")
    assert_true(any("acetaminophen" in flag["issue"] for flag in flags), f"Expected hidden acetaminophen duplicate flag, got {flags}")


def test_pair_safety_rules() -> None:
    simvastatin = fake_medication(1, "Simvastatin")
    amlodipine = fake_medication(2, "Amlodipine")
    flag = _curated_pair_flag(simvastatin, _canonical_name(simvastatin.name), amlodipine, _canonical_name(amlodipine.name))
    assert_true(flag is not None and flag["severity"] == "caution", f"Expected simvastatin+amlodipine caution, got {flag}")

    warfarin = fake_medication(3, "Warfarin")
    ceftriaxone = fake_medication(4, "Ceftriaxone")
    flag = _curated_pair_flag(warfarin, _canonical_name(warfarin.name), ceftriaxone, _canonical_name(ceftriaxone.name))
    assert_true(flag is not None and flag["severity"] == "review", f"Expected warfarin+ceftriaxone review, got {flag}")


def main() -> int:
    checks = [
        test_fuzzy_drug_search,
        test_drug_knowledge_local_cards,
        test_contextual_safety_flags,
        test_hidden_ingredient_duplicates,
        test_pair_safety_rules,
    ]
    for check in checks:
        check()
        print(f"OK {check.__name__}")
    print("Medication fuzzy search and safety smoke tests passed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"FAIL {exc}")
        sys.exit(1)
