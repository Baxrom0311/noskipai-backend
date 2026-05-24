from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Medication, User
from services.adherence_service import compute_adherence_rate, get_window_doses, is_due_dose, parse_medication_times, utc_now
from services.clinical_profile_service import clinical_profile_snapshot
from services.drug_knowledge_service import LOCAL_NAME_ALIASES, get_drug_knowledge
from services.llm_service import _load_json_object, get_llm_service
from services.medication_enrichment_service import medication_snapshot_for_analysis


logger = logging.getLogger(__name__)


DISCLAIMER_UZ = (
    "Bu tahlil shifokor yoki farmatsevt maslahatining o'rnini bosmaydi. "
    "Dori vaqtini, dozani yoki davolanishni o'zingizcha o'zgartirmang."
)

CUMULATIVE_INGREDIENT_LIMITS_MG = {
    "acetaminophen": {
        "review_at_mg": 3000,
        "caution_at_mg": 4000,
        "review_message": "Paratsetamol/acetaminophen bir nechta dorida takrorlanyapti va kunlik miqdor yuqori zonaga yaqin.",
        "caution_message": "Paratsetamol/acetaminophen bir nechta dorida takrorlanyapti va taxminiy kunlik miqdor 4000mg limitdan yuqori ko'rinyapti.",
    },
    "ibuprofen": {
        "review_at_mg": 1200,
        "caution_at_mg": 3200,
        "review_message": "Ibuprofen bir nechta manbadan kelayotgan bo'lishi mumkin; OTC kunlik zona bo'yicha tekshirish kerak.",
        "caution_message": "Ibuprofen taxminiy kunlik miqdori juda yuqori zonada ko'rinyapti.",
    },
}


class CandidateMedication:
    id = -1
    patient_id = -1
    start_date: date
    end_date = None
    is_active = True

    def __init__(self, payload: dict):
        self.name = str(payload.get("name") or "").strip()
        self.dosage = str(payload.get("dosage") or "").strip()
        self.frequency = str(payload.get("frequency") or "") or f"{len(payload.get('times') or [])} mahal / kun"
        self.times = json.dumps(payload.get("times") or [])
        self.instructions = payload.get("instructions")
        self.disease = payload.get("disease")
        self.created_at = utc_now()
        self.start_date = self.created_at.date()


def analyze_medication_intelligence(db: Session, user: User, *, use_ai: bool = True) -> dict:
    medications = list(
        db.scalars(
            select(Medication).where(Medication.patient_id == user.id, Medication.is_active.is_(True)).order_by(Medication.created_at.asc())
        ).all()
    )
    doses_7d = get_window_doses(db, user, 7)
    today_doses = get_window_doses(db, user, 1)
    clinical_profile = clinical_profile_snapshot(db, user)
    context = _build_context(db, user, medications, doses_7d, today_doses, clinical_profile)
    normalized_medications = _normalize_medications(medications, user.language)
    contraindication_flags = _contextual_safety_flags(user, medications, normalized_medications, clinical_profile)
    adherence_patterns = _medication_adherence_patterns(medications, doses_7d)
    schedule_advisor = _schedule_advisor(medications, user.language)
    deterministic = _deterministic_review(
        medications,
        doses_7d,
        normalized_medications=normalized_medications,
        contraindication_flags=contraindication_flags,
        adherence_patterns=adherence_patterns,
        schedule_advisor=schedule_advisor,
    )
    ai_review = _ai_review(context, deterministic, user.language) if use_ai else None
    merged = _merge_reviews(deterministic, ai_review)
    return {
        "generated_at": utc_now().isoformat(),
        "patient_id": user.id,
        "medications_reviewed": len(medications),
        "adherence_rate_7d": context["adherence_rate_7d"],
        "missed_doses_7d": context["missed_doses_7d"],
        "clinical_profile": clinical_profile,
        "schedule_complexity": _schedule_complexity(medications),
        "normalized_medications": normalized_medications,
        "contraindication_flags": contraindication_flags,
        "adherence_patterns": adherence_patterns,
        "schedule_advisor": schedule_advisor,
        "potential_interactions": merged["potential_interactions"][:6],
        "timing_suggestions": merged["timing_suggestions"][:6],
        "adherence_insights": merged["adherence_insights"][:5],
        "questions_for_doctor": merged["questions_for_doctor"][:6],
        "patient_message": merged["patient_message"],
        "data_sources": [
            "Patient medication schedule and adherence logs",
            "Curated MVP safety flags",
            "RxNorm ingredient reconciliation",
            "Patient-context contraindication screening",
            "Gemini analysis when configured",
            "Future adapter-ready: openFDA/DailyMed labels",
        ],
        "disclaimer": DISCLAIMER_UZ,
    }


def analyze_candidate_medication(db: Session, user: User, payload: dict) -> dict:
    """Review a medication before saving it, using current schedule as context."""
    current_medications = list(
        db.scalars(
            select(Medication).where(Medication.patient_id == user.id, Medication.is_active.is_(True)).order_by(Medication.created_at.asc())
        ).all()
    )
    candidate = CandidateMedication(payload)
    medications = [*current_medications, candidate]
    doses_7d = get_window_doses(db, user, 7)
    clinical_profile = clinical_profile_snapshot(db, user)
    normalized_medications = _normalize_medications(medications, user.language)
    contraindication_flags = _contextual_safety_flags(user, medications, normalized_medications, clinical_profile)
    schedule_advisor = _schedule_advisor(medications, user.language)
    deterministic = _deterministic_review(
        medications,
        doses_7d,
        normalized_medications=normalized_medications,
        contraindication_flags=contraindication_flags,
        schedule_advisor=schedule_advisor,
    )
    candidate_related_interactions = _candidate_related_interactions(
        deterministic.get("potential_interactions") or [],
        candidate,
    )
    candidate_related_flags = _candidate_related_context_flags(contraindication_flags, candidate)
    candidate_deterministic = {**deterministic, "potential_interactions": candidate_related_interactions}
    recommendation_level = _recommendation_level(candidate_deterministic)
    recommendation_level = _highest_recommendation_level(recommendation_level, _context_flags_level(candidate_related_flags))
    drug_knowledge = get_drug_knowledge(
        candidate.name,
        candidate.dosage,
        language=user.language,
        doses_per_day=len(parse_medication_times(candidate.times)),
    )
    recommendation_level = _highest_recommendation_level(recommendation_level, drug_knowledge["daily_dose_review"]["level"])
    review_required = recommendation_level != "ok"
    return {
        "generated_at": utc_now().isoformat(),
        "patient_id": user.id,
        "candidate": _med_payload(candidate),
        "clinical_profile": clinical_profile,
        "drug_knowledge": drug_knowledge,
        "current_medications": [_med_payload(medication) for medication in current_medications],
        "normalized_medications": normalized_medications,
        "contraindication_flags": candidate_related_flags,
        "patient_context_flags": [flag for flag in contraindication_flags if flag not in candidate_related_flags][:6],
        "schedule_advisor": schedule_advisor,
        "medications_reviewed": len(medications),
        "review_required": review_required or bool(drug_knowledge["warnings"]),
        "recommendation_level": recommendation_level,
        "schedule_complexity": _schedule_complexity(medications),
        "potential_interactions": candidate_related_interactions[:6],
        "patient_context_interactions": [
            interaction
            for interaction in deterministic["potential_interactions"]
            if interaction not in candidate_related_interactions
        ][:6],
        "timing_suggestions": _dedupe(
            [*deterministic["timing_suggestions"], drug_knowledge["administration_review"]["timing_message"], *drug_knowledge["administration_review"]["timing_suggestions"]]
        )[:8],
        "adherence_insights": deterministic["adherence_insights"][:5],
        "questions_for_doctor": _dedupe([*deterministic["questions_for_doctor"], *drug_knowledge["questions_for_doctor"]])[:8],
        "patient_message": _candidate_patient_message(candidate, review_required or bool(drug_knowledge["warnings"]), recommendation_level),
        "disclaimer": DISCLAIMER_UZ,
    }


def _build_context(
    db: Session,
    user: User,
    medications: list[Medication],
    doses_7d: list[dict],
    today_doses: list[dict],
    clinical_profile: dict,
) -> dict:
    adherence_rate = compute_adherence_rate(db, user.id, 7)
    missed = sum(1 for dose in doses_7d if dose["status"] == "missed")
    late = sum(1 for dose in doses_7d if dose["status"] == "late")
    return {
        "language": user.language,
        "age": user.age,
        "conditions": sorted({med.disease for med in medications if med.disease}),
        "clinical_profile": clinical_profile,
        "adherence_rate_7d": adherence_rate,
        "missed_doses_7d": missed,
        "late_doses_7d": late,
        "medications": [_med_payload(med) for med in medications],
        "today": [
            {
                "name": dose["medication"].name,
                "time": dose["scheduled_time"].isoformat(),
                "status": dose["status"],
            }
            for dose in today_doses
        ],
    }


def _med_payload(medication) -> dict:
    return {
        "id": medication.id,
        "name": medication.name,
        "dosage": medication.dosage,
        "frequency": medication.frequency,
        "times": parse_medication_times(medication.times),
        "disease": medication.disease,
        "instructions": medication.instructions,
    }


def _deterministic_review(
    medications: list[Medication],
    doses_7d: list[dict],
    *,
    normalized_medications: list[dict] | None = None,
    contraindication_flags: list[dict] | None = None,
    adherence_patterns: list[dict] | None = None,
    schedule_advisor: dict | None = None,
) -> dict:
    interactions: list[dict] = []
    timing: list[str] = []
    insights: list[str] = []
    questions: list[str] = []
    names = [(med, _canonical_name(med.name)) for med in medications]

    for left_idx, (left, left_name) in enumerate(names):
        for right, right_name in names[left_idx + 1 :]:
            flag = _curated_pair_flag(left, left_name, right, right_name)
            if flag:
                interactions.append(flag)
                questions.append(flag["doctor_question"])

    by_time: dict[str, list[Medication]] = defaultdict(list)
    for med in medications:
        for time in parse_medication_times(med.times):
            by_time[time].append(med)
    for time, meds in sorted(by_time.items()):
        if len(meds) >= 3:
            names_text = ", ".join(med.name for med in meds[:4])
            timing.append(f"{time} da {len(meds)} ta dori bor: {names_text}. Shifokordan jadvalni soddalashtirish mumkinmi deb so'rang.")
            questions.append(f"{time} dagi dorilarni bir vaqtda ichish to'g'rimi yoki ayrimlarini ajratish kerakmi?")

    exposure_flags, exposure_ingredients = _active_ingredient_exposure_flags(normalized_medications or [])
    for flag in exposure_flags:
        interactions.append(flag)
        questions.append(flag["doctor_question"])

    duplicate_groups = _duplicate_active_ingredients(names)
    for group in duplicate_groups:
        canonical_group = {_canonical_name(name) for name in group}
        if canonical_group & exposure_ingredients:
            continue
        interactions.append(
            {
                "severity": "review",
                "medications": group,
                "issue": "Nomlari o'xshash dorilar bor; bir xil faol modda takrorlanmaganini tekshirish kerak.",
                "patient_action": "Dorini to'xtatmang, lekin qutisi/retseptini shifokor yoki farmatsevtga ko'rsating.",
                "doctor_question": f"{', '.join(group)} bir xil faol modda yoki dublikat emasmi?",
                "evidence_source": "Local duplicate-name check",
            }
        )
        questions.append(f"{', '.join(group)} bir xil faol modda yoki dublikat emasmi?")

    for ingredient, group in _rxnorm_duplicate_active_ingredients(normalized_medications or []).items():
        if ingredient in exposure_ingredients:
            continue
        interactions.append(
            {
                "severity": "review",
                "medications": group,
                "issue": f"RxNorm bo'yicha bir xil faol modda takrorlanishi mumkin: {ingredient}.",
                "patient_action": "Dorini o'zingizcha to'xtatmang yoki qo'shmang; qutisi/retseptini shifokor yoki farmatsevtga ko'rsating.",
                "doctor_question": f"{', '.join(group)} tarkibidagi {ingredient} dublikat dozaga olib kelmayaptimi?",
                "evidence_source": "RxNorm ingredient reconciliation; verify clinically",
            }
        )
        questions.append(f"{', '.join(group)} tarkibidagi {ingredient} dublikat dozaga olib kelmayaptimi?")

    for flag in contraindication_flags or []:
        questions.append(flag["doctor_question"])

    missed = sum(1 for dose in doses_7d if dose["status"] == "missed")
    late = sum(1 for dose in doses_7d if dose["status"] == "late")
    if missed:
        insights.append(f"So'nggi 7 kunda {missed} ta missed doza bor. AI chat sababini ajratishi kerak: unutish, yon ta'sir yoki chalkashuv.")
    if late:
        insights.append(f"So'nggi 7 kunda {late} ta kech ichilgan doza bor. Reminder vaqtini odatga bog'lash foydali bo'lishi mumkin.")
    if len(medications) >= 4:
        insights.append("Dori soni ko'p. Bemor uchun bitta asosiy 'keyingi doza' oqimi muhim, aks holda jadval chalkashadi.")
    for pattern in (adherence_patterns or [])[:3]:
        if pattern["problem_level"] != "low":
            insights.append(pattern["action_hint"])
    for flag in (contraindication_flags or [])[:3]:
        insights.append(f"{flag['medication_name']}: {flag['issue']}")
    for gap_rule in (schedule_advisor or {}).get("timing_gap_rules", [])[:4]:
        timing.append(gap_rule["issue"])
        questions.append(gap_rule["doctor_question"])
    for step in (schedule_advisor or {}).get("optimization_steps", [])[:2]:
        insights.append(step)

    return {
        "potential_interactions": interactions,
        "timing_suggestions": timing,
        "adherence_insights": insights,
        "questions_for_doctor": list(dict.fromkeys(questions)),
        "patient_message": _fallback_patient_message(bool(interactions or timing), missed),
    }


def _medication_adherence_patterns(medications: list[Medication], doses_7d: list[dict]) -> list[dict]:
    buckets = {
        med.id: {
            "medication_id": med.id,
            "medication_name": med.name,
            "dosage": med.dosage,
            "total_due": 0,
            "taken": 0,
            "late": 0,
            "missed": 0,
            "skipped": 0,
            "upcoming": 0,
            "recent_statuses": [],
        }
        for med in medications
    }

    for dose in doses_7d:
        medication = dose["medication"]
        bucket = buckets.get(medication.id)
        if bucket is None:
            continue

        status = str(dose.get("status") or "upcoming")
        bucket["recent_statuses"].append(
            {
                "scheduled_time": dose["scheduled_time"].isoformat(),
                "local_date": str(dose.get("local_date") or ""),
                "status": status,
            }
        )

        if not is_due_dose(dose.get("log"), dose["scheduled_time"]):
            bucket["upcoming"] += 1
            continue

        bucket["total_due"] += 1
        if status == "taken":
            bucket["taken"] += 1
        elif status == "late":
            bucket["late"] += 1
        elif status == "skipped":
            bucket["skipped"] += 1
        else:
            bucket["missed"] += 1

    patterns: list[dict] = []
    for bucket in buckets.values():
        total_due = int(bucket["total_due"])
        taken = int(bucket["taken"])
        late = int(bucket["late"])
        missed = int(bucket["missed"])
        skipped = int(bucket["skipped"])
        completed = taken + late
        adherence_rate = round((completed / total_due) * 100, 1) if total_due else None
        problem_level = _pattern_problem_level(total_due, adherence_rate, missed, late, skipped)
        bucket["adherence_rate"] = adherence_rate
        bucket["problem_level"] = problem_level
        bucket.update(
            {
                "action_hint": _pattern_action_hint(bucket, problem_level),
                "recent_statuses": bucket["recent_statuses"][-10:],
            }
        )
        patterns.append(bucket)

    priority = {"high": 0, "medium": 1, "low": 2}
    return sorted(
        patterns,
        key=lambda item: (
            priority.get(str(item["problem_level"]), 3),
            -int(item["missed"]),
            -int(item["late"]),
            str(item["medication_name"]).lower(),
        ),
    )


def _pattern_problem_level(total_due: int, adherence_rate: float | None, missed: int, late: int, skipped: int) -> str:
    if not total_due:
        return "low"
    if missed >= 2 or skipped >= 2 or (adherence_rate is not None and adherence_rate < 70):
        return "high"
    if missed == 1 or skipped == 1 or late >= 2 or (adherence_rate is not None and adherence_rate < 90):
        return "medium"
    return "low"


def _pattern_action_hint(pattern: dict, problem_level: str) -> str:
    name = str(pattern["medication_name"])
    rate = pattern.get("adherence_rate")
    rate_text = f"{rate}%" if rate is not None else "hali yetarli data yo'q"
    if problem_level == "high":
        return (
            f"{name} bo'yicha 7 kunlik adherence {rate_text}. Bu dori uchun sababni alohida ajrating: "
            "yon ta'sir, vaqt noqulayligi yoki chalkashuv."
        )
    if int(pattern.get("late") or 0) >= 2:
        return f"{name} ko'pincha kech ichilyapti. Reminder vaqtini odatga yaqinroq surish yoki ovqat bilan bog'lash kerak."
    if problem_level == "medium":
        return f"{name} bo'yicha kichik uzilish bor. Bugun AI chatdan 'nega o'tkazdim?' savolini ochib sababni aniqlang."
    return f"{name} bo'yicha 7 kunlik pattern barqaror. Shu oddiy jadvalni saqlang."


def _contextual_safety_flags(user: User, medications: list[Medication], normalized_medications: list[dict], clinical_profile: dict) -> list[dict]:
    normalized_by_id = {item["id"]: item for item in normalized_medications}
    signals_by_id = {med.id: _medication_signal_names(med, normalized_by_id.get(med.id)) for med in medications}
    condition_names = {
        *_condition_names_from_medications(medications),
        *_condition_names_from_profile(clinical_profile),
    }
    has_tb_context = "tb" in condition_names or any(_has_any(signals, TB_LIVER_MEDICATIONS) for signals in signals_by_id.values())
    has_hypertension_context = bool({"hypertension", "blood_pressure"} & condition_names)
    has_diabetes_context = "diabetes" in condition_names
    age = user.age or 0
    is_female = str(user.gender or "").lower() == "female"
    allergies = {_canonical_name(item) for item in clinical_profile.get("allergies") or []}
    has_liver_profile = bool(clinical_profile.get("liver_disease"))
    has_kidney_profile = bool(clinical_profile.get("kidney_disease"))
    pregnancy_status = str(clinical_profile.get("pregnancy_status") or "")
    alcohol_use = str(clinical_profile.get("alcohol_use") or "")
    has_pregnancy_context = pregnancy_status in {"pregnant", "planning", "unknown"} and is_female
    has_alcohol_context = alcohol_use in {"weekly", "daily"}

    flags: list[dict] = []
    tb_liver_meds = [med for med in medications if _has_any(signals_by_id[med.id], TB_LIVER_MEDICATIONS)]
    rifamycin_meds = [med for med in medications if _has_any(signals_by_id[med.id], RIFAMYCINS)]
    anticoagulant_meds = [med for med in medications if _has_any(signals_by_id[med.id], ANTICOAGULANTS)]
    nsaid_meds = [med for med in medications if _has_any(signals_by_id[med.id], NSAIDS)]
    acetaminophen_meds = [med for med in medications if _has_any(signals_by_id[med.id], ACETAMINOPHEN_NAMES)]
    metformin_meds = [med for med in medications if _has_any(signals_by_id[med.id], {"metformin"})]
    diabetes_meds = [med for med in medications if _has_any(signals_by_id[med.id], DIABETES_MEDICATION_NAMES)]
    ace_arb_meds = [med for med in medications if _has_any(signals_by_id[med.id], ACE_ARB_NAMES)]
    potassium_raising_meds = [med for med in medications if _has_any(signals_by_id[med.id], POTASSIUM_RAISING_NAMES)]
    potassium_supplement_meds = [med for med in medications if _has_any(signals_by_id[med.id], POTASSIUM_SUPPLEMENT_NAMES)]
    diuretic_meds = [med for med in medications if _has_any(signals_by_id[med.id], DIURETIC_NAMES)]
    metronidazole_meds = [med for med in medications if _has_any(signals_by_id[med.id], METRONIDAZOLE_NAMES)]
    cephalosporin_meds = [med for med in medications if _has_any(signals_by_id[med.id], CEPHALOSPORIN_NAMES)]
    metamizole_meds = [med for med in medications if _has_any(signals_by_id[med.id], METAMIZOLE_NAMES)]
    drotaverine_meds = [med for med in medications if _has_any(signals_by_id[med.id], DROTAVERINE_NAMES)]
    sedating_antihistamine_meds = [med for med in medications if _has_any(signals_by_id[med.id], SEDATING_ANTIHISTAMINE_NAMES)]
    decongestant_meds = [med for med in medications if _has_any(signals_by_id[med.id], DECONGESTANT_NAMES)]
    beta_blocker_meds = [med for med in medications if _has_any(signals_by_id[med.id], BETA_BLOCKER_NAMES)]
    statin_meds = [med for med in medications if _has_any(signals_by_id[med.id], STATIN_NAMES)]

    for medication in medications:
        med_signals = signals_by_id[medication.id]
        if allergies and _matches_allergy(med_signals, allergies):
            if _has_any(med_signals, CEPHALOSPORIN_NAMES) and bool(allergies & PENICILLIN_ALLERGY_NAMES):
                continue
            flags.append(
                _context_flag(
                    "urgent",
                    medication,
                    "Bu dori bemor kiritgan allergiya tarixi bilan mos kelishi mumkin.",
                    "Dorini boshlash yoki davom ettirishdan oldin allergiya tarixini shifokor/farmatsevt bilan zudlik bilan tasdiqlang.",
                    f"{medication.name} mening allergiya tarixim bilan xavfsizmi?",
                    patient_context=f"allergies={', '.join(sorted(allergies))}",
                    evidence_source="Patient-entered allergy profile + medication name/ingredient match; verify clinically",
                )
            )

    if cephalosporin_meds and allergies and bool(allergies & PENICILLIN_ALLERGY_NAMES):
        flags.append(
            _context_flag(
                "urgent",
                cephalosporin_meds[0],
                "Penicillin allergiya tarixi bor va cephalosporin antibiotik qo'shilyapti; cross-reactivity yoki allergiya tarixi aniqlashtirilishi kerak.",
                "Antibiotikni boshlashdan oldin allergiya turi, og'irligi va alternativani shifokor/farmatsevt bilan zudlik bilan tasdiqlang.",
                "Penicillin allergiyam bo'lsa, bu cephalosporin antibiotikni ichish xavfsizmi?",
                related=cephalosporin_meds[:3],
                patient_context=f"allergies={', '.join(sorted(allergies))}; cephalosporin screen",
                evidence_source="Patient allergy profile + curated beta-lactam cross-sensitivity screen; verify clinically",
            )
        )

    if len(tb_liver_meds) >= 2:
        severity = "urgent" if has_liver_profile or alcohol_use == "daily" else "caution" if age >= 50 or has_alcohol_context else "review"
        flags.append(
            _context_flag(
                severity,
                tb_liver_meds[0],
                "TB dorilarining bir nechtasi jigar bilan bog'liq monitoring talab qilishi mumkin.",
                "Sariqlik, kuchli holsizlik, qorin og'rig'i, ko'ngil aynishi kuchaysa shifokorga xabar bering; dorini o'zingizcha to'xtatmang.",
                "Bu TB kombinatsiyasida jigar monitoringi va red-flag belgilarini qanday kuzatish kerak?",
                related=tb_liver_meds,
                patient_context=f"TB treatment cluster; age={age or 'unknown'}; liver_disease={has_liver_profile}; alcohol={alcohol_use or 'unknown'}",
                evidence_source="Curated rule informed by MedlinePlus isoniazid/rifampin patient warnings; verify clinically",
            )
        )

    for medication in rifamycin_meds:
        if anticoagulant_meds:
            flags.append(
                _context_flag(
                    "urgent",
                    medication,
                    "Rifampin/rifampitsin ayrim qon suyultiruvchi dorilar ta'sirini sezilarli o'zgartirishi yoki kamaytirishi mumkin.",
                    "Bu kombinatsiyani o'zingizcha boshlamang; bugunoq shifokor yoki farmatsevt bilan tasdiqlang.",
                    "Rifampin bilan bu qon suyultiruvchi dorini birga qabul qilishdan qochish kerakmi yoki alternativ reja bormi?",
                    related=[medication, *anticoagulant_meds[:3]],
                    patient_context="rifamycin plus anticoagulant/DOAC safety screen",
                    evidence_source="DailyMed labels for rivaroxaban/apixaban/dabigatran warn against rifampin/strong P-gp/CYP3A inducers; verify clinically",
                )
            )
        if is_female and 15 <= age <= 55:
            flags.append(
                _context_flag(
                    "caution" if has_pregnancy_context else "review",
                    medication,
                    "Rifampin/rifampitsin hormonal kontratsepsiya samaradorligini pasaytirishi mumkin.",
                    "Homiladorlik, rejalashtirish yoki hormonal kontratsepsiya bo'lsa, shifokor bilan muqobil himoya va dori rejasini tasdiqlang.",
                    "Rifampin qabul qilayotganimda hormonal kontratsepsiya yoki homiladorlikdan himoyalanish bo'yicha nima qilishim kerak?",
                    patient_context=f"female reproductive-age safety screen; pregnancy_status={pregnancy_status or 'unknown'}",
                    evidence_source="MedlinePlus rifampin patient warning; verify clinically",
                )
            )
        if any(not _has_any(signals_by_id[other.id], TB_LIVER_MEDICATIONS) for other in medications if other.id != medication.id):
            flags.append(
                _context_flag(
                    "caution",
                    medication,
                    "Rifampin ko'p dorilar bilan ta'sirlashishi mumkin; yangi dori qo'shilganda alohida tekshiruv kerak.",
                    "Retseptsiz yoki yangi dorini boshlashdan oldin shifokor/farmatsevtga rifampin ichayotganingizni ayting.",
                    "Rifampin mening boshqa dorilarimning ta'sirini kamaytirmaydimi yoki kuchaytirmaydimi?",
                    related=[medication, *[other for other in medications if other.id != medication.id][:3]],
                    patient_context="rifamycin interaction hotspot",
                    evidence_source="MedlinePlus rifampin interaction warning; verify clinically",
                )
            )

    for medication in nsaid_meds:
        if has_hypertension_context or has_kidney_profile or age >= 60:
            severity = "urgent" if has_kidney_profile and (has_hypertension_context or age >= 60) else "caution" if has_hypertension_context or has_kidney_profile or age >= 60 else "review"
            flags.append(
                _context_flag(
                    severity,
                    medication,
                    "NSAID guruhidagi og'riq qoldiruvchi dori qon bosimi, buyrak va oshqozon/qon ketish xavfi bo'yicha tekshirilishi kerak.",
                    "Og'riq qoldiruvchi dorini muntazam ichishdan oldin shifokor yoki farmatsevt bilan tasdiqlang.",
                    "Bu NSAID mening qon bosimim, buyragim yoki oshqozon xavfim uchun xavfsizmi?",
                    related=[medication],
                    patient_context=f"hypertension={has_hypertension_context}; kidney_disease={has_kidney_profile}; age={age or 'unknown'}",
                    evidence_source="MedlinePlus ibuprofen/NSAID patient warnings; verify clinically",
                )
            )
        if ace_arb_meds:
            flags.append(
                _context_flag(
                    "caution",
                    medication,
                    "NSAID + qon bosimi dorisi kombinatsiyasida buyrak funksiyasi va qon bosimi bo'yicha tekshiruv kerak bo'lishi mumkin.",
                    "Bu dorilarni birga muntazam qabul qilishdan oldin farmatsevt/shifokor bilan tasdiqlang.",
                    "NSAID va qon bosimi dorisini birga ichsam, buyrak yoki bosim monitoringi kerakmi?",
                    related=[medication, *ace_arb_meds[:2]],
                    patient_context="NSAID plus ACE/ARB-like medication screen",
                    evidence_source="Curated medication-safety rule; verify clinically",
                )
            )
        if ace_arb_meds and diuretic_meds:
            flags.append(
                _context_flag(
                    "caution" if not has_kidney_profile else "urgent",
                    medication,
                    "NSAID + qon bosimi dorisi + diuretik kombinatsiyasi buyrak funksiyasi bo'yicha alohida tekshiruv talab qilishi mumkin.",
                    "Bu uchlikni muntazam qabul qilishdan oldin shifokor/farmatsevt bilan tasdiqlang; suvsizlanish yoki holsizlik bo'lsa murojaat qiling.",
                    "NSAID + ACE/ARB + diuretik kombinatsiyasida buyrak monitoringi kerakmi?",
                    related=[medication, *ace_arb_meds[:2], *diuretic_meds[:2]],
                    patient_context="NSAID plus ACE/ARB plus diuretic screen",
                    evidence_source="Curated triple-whammy kidney safety rule; verify clinically",
                )
            )

    if ace_arb_meds and potassium_raising_meds:
        flags.append(
            _context_flag(
                "caution" if not has_kidney_profile else "urgent",
                ace_arb_meds[0],
                "Qon bosimi/buyrak dorisi potassiumni oshiruvchi dori yoki potassium supplement bilan birga bo'lsa qonda kaliy oshishi tekshirilsin.",
                "Kaliy qo'shimchasi yoki spironolactone bilan birga qabul qilishni shifokor/farmatsevtga ko'rsating; qon tahlili kerak bo'lishi mumkin.",
                "Bu kombinatsiyada kaliy va buyrak funksiyasi monitoringi kerakmi?",
                related=[*ace_arb_meds[:2], *potassium_raising_meds[:3]],
                patient_context=f"ACE/ARB plus potassium-raising screen; kidney_disease={has_kidney_profile}",
                evidence_source="Curated hyperkalemia safety rule; verify clinically",
            )
        )
    elif potassium_supplement_meds and any(_has_any(signals_by_id[med.id], {"spironolactone"}) for med in medications):
        flags.append(
            _context_flag(
                "caution" if not has_kidney_profile else "urgent",
                potassium_supplement_meds[0],
                "Potassium supplement spironolactone bilan birga bo'lsa qonda kaliy oshishi xavfi tekshirilsin.",
                "Bu kombinatsiyani shifokor/farmatsevt bilan tasdiqlang; kaliy va buyrak tahlili kerak bo'lishi mumkin.",
                "Potassium supplement va spironolactone birga xavfsizmi?",
                related=[*potassium_supplement_meds[:2], *[med for med in medications if _has_any(signals_by_id[med.id], {'spironolactone'})][:2]],
                patient_context=f"potassium plus spironolactone screen; kidney_disease={has_kidney_profile}",
                evidence_source="Curated hyperkalemia safety rule; verify clinically",
            )
        )

    for medication in acetaminophen_meds:
        if has_tb_context or tb_liver_meds or has_liver_profile or has_alcohol_context:
            flags.append(
                _context_flag(
                    "caution" if has_liver_profile or alcohol_use == "daily" else "review",
                    medication,
                    "Paratsetamol/acetaminophen jigar orqali metabolizm bo'ladi; TB dorilari bilan birga umumiy jigar yuklamasi tekshirilsin.",
                    "Boshqa shamollash/og'riq dorilarida ham paratsetamol bor-yo'qligini tekshiring va kunlik miqdorni oshirmang.",
                    "Paratsetamolni TB dorilarim bilan ichsam, kunlik limit va jigar monitoringi qanday bo'lishi kerak?",
                    related=[medication, *tb_liver_meds[:3]],
                    patient_context=f"acetaminophen liver context; liver_disease={has_liver_profile}; alcohol={alcohol_use or 'unknown'}",
                    evidence_source="MedlinePlus acetaminophen liver warning + TB medication monitoring context; verify clinically",
                )
            )

    for medication in metformin_meds:
        if age >= 60 or has_hypertension_context or has_diabetes_context or has_kidney_profile:
            flags.append(
                _context_flag(
                    "caution" if has_kidney_profile else "review",
                    medication,
                    "Metformin uchun buyrak funksiyasi va qand tushib ketish belgilarini davriy tekshirish muhim bo'lishi mumkin.",
                    "Qaltirash, terlash, kuchli holsizlik yoki ovqatlanish uzilishi bo'lsa shifokor aytgan rejaga amal qiling.",
                    "Metformin uchun buyrak funksiyasi va qand monitoringi qanchalik tez-tez kerak?",
                    patient_context=f"diabetes={has_diabetes_context}; hypertension={has_hypertension_context}; kidney_disease={has_kidney_profile}; age={age or 'unknown'}",
                    evidence_source="Curated diabetes-medication monitoring rule; verify clinically",
                )
            )

    for medication in metronidazole_meds:
        if has_alcohol_context:
            flags.append(
                _context_flag(
                    "caution" if alcohol_use != "daily" else "urgent",
                    medication,
                    "Metronidazole va alkohol birga noxush reaksiyalar berishi mumkin; bemorning alkohol konteksti bor.",
                    "Kurs davomida va tugagandan keyin qancha muddat alkoholni cheklash kerakligini shifokor/farmatsevt bilan tasdiqlang.",
                    "Metronidazole qabul qilayotganda va tugagandan keyin alkoholni qancha muddat cheklashim kerak?",
                    related=[medication],
                    patient_context=f"metronidazole alcohol screen; alcohol={alcohol_use}",
                    evidence_source="MedlinePlus/DailyMed metronidazole alcohol warning; verify clinically",
                )
            )

    for medication in metamizole_meds:
        if age >= 60 or has_liver_profile or has_kidney_profile or has_pregnancy_context:
            flags.append(
                _context_flag(
                    "caution" if has_pregnancy_context or has_kidney_profile else "review",
                    medication,
                    "Analgin/metamizole ayrim bozorlarda qon va allergik reaksiyalar xavfi sabab ehtiyotkorlik bilan ishlatiladi; bemor konteksti tekshirilsin.",
                    "Og'riq/qizilni tushirish uchun muntazam ishlatishdan oldin shifokor/farmatsevt bilan tasdiqlang; toshma, nafas qisilishi, isitma yoki tomoq og'rig'i bo'lsa murojaat qiling.",
                    "Analgin/metamizole mening yoshim, buyrak/jigar holatim yoki homiladorlik kontekstida xavfsizmi?",
                    related=[medication],
                    patient_context=f"metamizole screen; age={age or 'unknown'}; kidney={has_kidney_profile}; liver={has_liver_profile}; pregnancy={pregnancy_status or 'unknown'}",
                    evidence_source="Curated metamizole safety screen; verify locally/clinically",
                )
            )
        if anticoagulant_meds or nsaid_meds:
            flags.append(
                _context_flag(
                    "review",
                    medication,
                    "Analgin/metamizole boshqa og'riq qoldiruvchi yoki qon suyultiruvchi dorilar bilan birga ishlatilayotgan bo'lishi mumkin; dublikat/risk tekshirilsin.",
                    "Og'riq qoldiruvchilarni bir-biriga qo'shib ichmang; qaysi birini va qancha muddat ichishni farmatsevt/shifokor bilan tasdiqlang.",
                    "Analgin/metamizole boshqa og'riq qoldiruvchi yoki qon suyultiruvchi dorilarim bilan birga xavfsizmi?",
                    related=[medication, *anticoagulant_meds[:2], *nsaid_meds[:2]],
                    patient_context="metamizole plus analgesic/anticoagulant screen",
                    evidence_source="Curated duplicate analgesic safety screen; verify clinically",
                )
            )

    for medication in drotaverine_meds:
        if has_hypertension_context or ace_arb_meds or beta_blocker_meds or diuretic_meds:
            flags.append(
                _context_flag(
                    "review",
                    medication,
                    "No-shpa/drotaverine qon bosimi dorilari fonida bosh aylanishi yoki bosim pasayishi simptomlari bo'yicha tekshirilishi kerak.",
                    "Agar bosh aylanishi, hushdan ketish, kuchli holsizlik bo'lsa shifokorga xabar bering; dori jadvalini o'zingizcha o'zgartirmang.",
                    "No-shpa/drotaverine qon bosimi dorilarim bilan birga ichilganda nimalarni kuzatishim kerak?",
                    related=[medication, *ace_arb_meds[:2], *beta_blocker_meds[:2], *diuretic_meds[:2]],
                    patient_context="drotaverine plus blood-pressure medication screen",
                    evidence_source="Curated hypotension-symptom screen; verify clinically",
                )
            )

    for medication in sedating_antihistamine_meds:
        if age >= 60 or has_alcohol_context:
            flags.append(
                _context_flag(
                    "caution" if age >= 60 else "review",
                    medication,
                    "Suprastin/Dimedrol kabi uyqu beruvchi antihistaminlar keksa bemor yoki alkohol kontekstida yiqilish, uyquchanlik va chalkashuv xavfini oshirishi mumkin.",
                    "Transport haydamang, alkohol bilan qo'shmang va kuchli uyquchanlik/chalkashuv bo'lsa shifokorga xabar bering.",
                    "Bu antihistamin mening yoshim yoki alkohol kontekstimda xavfsizmi, uyqu bermaydigan alternativ bormi?",
                    related=[medication],
                    patient_context=f"sedating antihistamine screen; age={age or 'unknown'}; alcohol={alcohol_use or 'unknown'}",
                    evidence_source="Curated first-generation antihistamine safety screen; verify clinically",
                )
            )

    for medication in decongestant_meds:
        if has_hypertension_context or age >= 60:
            flags.append(
                _context_flag(
                    "caution" if has_hypertension_context else "review",
                    medication,
                    "Shamollash dorisi tarkibidagi decongestant (masalan phenylephrine) qon bosimi/yurak urishi kontekstida tekshirilishi kerak.",
                    "Qon bosimi baland bo'lsa yoki yurak urishi tezlashsa, bu dorini davom ettirishdan oldin farmatsevt/shifokor bilan tasdiqlang.",
                    "Bu shamollash dorisidagi decongestant mening qon bosimim uchun xavfsizmi?",
                    related=[medication],
                    patient_context=f"decongestant screen; hypertension={has_hypertension_context}; age={age or 'unknown'}",
                    evidence_source="Curated OTC cold-medicine decongestant safety screen; verify clinically",
                )
            )

    if beta_blocker_meds and (has_diabetes_context or diabetes_meds):
        flags.append(
            _context_flag(
                "review",
                beta_blocker_meds[0],
                "Beta-blocker qand tushib ketish belgilarini sezishni qiyinlashtirishi mumkin; diabet dorilari bilan monitoring reja kerak.",
                "Qand monitoringi va gipoglikemiya belgilarini shifokor aytgan tartibda kuzating.",
                "Beta-blocker diabet dorilarim bilan qand tushib ketish belgilarini yashirishi mumkinmi?",
                related=[*beta_blocker_meds[:2], *diabetes_meds[:3]],
                patient_context="beta-blocker plus diabetes context screen",
                evidence_source="Curated beta-blocker/diabetes monitoring rule; verify clinically",
            )
        )

    if statin_meds and age >= 60:
        flags.append(
            _context_flag(
                "review",
                statin_meds[0],
                "Statin qabul qilayotgan bemorda yangi antibiotik yoki mushak og'rig'i bo'lsa reja qayta tekshirilishi kerak.",
                "Mushak og'rig'i, kuchsizlik yoki siydik rangi qorayishi bo'lsa shifokorga xabar bering.",
                "Statinim bilan yangi antibiotik/dorilarim xavfsizmi va mushak belgilarini qanday kuzataman?",
                related=statin_meds[:3],
                patient_context=f"statin monitoring screen; age={age or 'unknown'}",
                evidence_source="Curated statin muscle-symptom safety screen; verify clinically",
            )
        )

    return _dedupe_context_flags(flags)[:8]


TB_LIVER_MEDICATIONS = {"isoniazid", "rifampin", "rifampicin", "pyrazinamide"}
RIFAMYCINS = {"rifampin", "rifampicin", "rifapentine", "rifabutin"}
DOAC_NAMES = {"rivaroxaban", "xarelto", "apixaban", "eliquis", "dabigatran", "pradaxa", "edoxaban", "savaysa"}
ANTICOAGULANTS = {*DOAC_NAMES, "warfarin"}
NSAIDS = {"ibuprofen", "naproxen", "diclofenac", "ketorolac", "indomethacin", "aspirin"}
ACETAMINOPHEN_NAMES = {"acetaminophen", "paracetamol", "paratsetamol", "parasetamol"}
ACE_ARB_NAMES = {"lisinopril", "enalapril", "ramipril", "captopril", "losartan", "valsartan", "candesartan"}
POTASSIUM_SUPPLEMENT_NAMES = {"potassium", "potassium chloride", "kaliy", "kaliy xlorid"}
POTASSIUM_RAISING_NAMES = {*POTASSIUM_SUPPLEMENT_NAMES, "spironolactone"}
DIURETIC_NAMES = {"hydrochlorothiazide", "furosemide", "spironolactone"}
METRONIDAZOLE_NAMES = {"metronidazole", "metronidazol", "flagyl"}
HIGH_RISK_STATINS = {"simvastatin", "lovastatin"}
MODERATE_RISK_STATINS = {"atorvastatin", "rosuvastatin"}
STATIN_NAMES = {*HIGH_RISK_STATINS, *MODERATE_RISK_STATINS}
CYP3A_MACROLIDES = {"clarithromycin", "erythromycin", "klaritromitsin", "eritromitsin"}
HORMONAL_CONTRACEPTIVES = {"ethinyl estradiol", "levonorgestrel", "oral contraceptive", "birth control", "kontratseptiv"}
CEPHALOSPORIN_NAMES = {"ceftriaxone", "cefixime", "cefazolin", "cephalexin", "cefuroxime", "cefepime", "rocephin", "suprax"}
PENICILLIN_ALLERGY_NAMES = {"penicillin", "penitsillin", "amoxicillin", "amoksitsillin", "amoxicillin clavulanate", "amoksiklav", "amoxiclav", "augmentin"}
METAMIZOLE_NAMES = {"metamizole", "metamizol", "analgin", "dipyrone"}
DROTAVERINE_NAMES = {"drotaverine", "drotaverin", "no shpa", "no-shpa", "noshpa"}
SEDATING_ANTIHISTAMINE_NAMES = {"diphenhydramine", "dimedrol", "chloropyramine", "suprastin", "pheniramine", "chlorpheniramine"}
DECONGESTANT_NAMES = {"phenylephrine", "pseudoephedrine"}
BETA_BLOCKER_NAMES = {"bisoprolol", "metoprolol", "carvedilol"}
CALCIUM_CHANNEL_BLOCKER_NAMES = {"amlodipine"}
DIABETES_MEDICATION_NAMES = {"metformin", "insulin", "glibenclamide", "glyburide", "gliclazide"}
ALLERGY_CROSS_REACTIVITY_GROUPS = [
    {*PENICILLIN_ALLERGY_NAMES, *CEPHALOSPORIN_NAMES},
    {"aspirin", "nsaid", "nsaids", "ibuprofen", "naproxen", "diclofenac", "diklofenak", "ketorolac"},
    {"sulfa", "sulfonamide", "sulfamethoxazole", "trimethoprim sulfamethoxazole", "co-trimoxazole", "biseptol"},
]
LEVOTHYROXINE_NAMES = {"levothyroxine", "levotiroksin", "euthyrox", "eutiroks"}
MINERAL_BINDER_NAMES = {
    "calcium",
    "calcium carbonate",
    "ferrous sulfate",
    "iron",
    "temir",
    "zinc",
    "rux",
    "magnesium",
    "antacid",
    "antatsid",
    "aluminum hydroxide",
    "magnesium hydroxide",
    "sucralfate",
    "sukralfat",
}
FLUOROQUINOLONE_NAMES = {"ciprofloxacin", "siprofloksatsin", "cipro", "levofloxacin", "moxifloxacin"}
TETRACYCLINE_NAMES = {"doxycycline", "doksitsiklin", "tetracycline"}
BISPHOSPHONATE_NAMES = {"alendronate", "alendronat", "fosamax"}


def _medication_signal_names(medication: Medication, normalized: dict | None) -> set[str]:
    names = {_canonical_name(medication.name)}
    if normalized:
        names.add(_canonical_name(str(normalized.get("rxnorm_name") or "")))
        for ingredient in normalized.get("ingredients") or []:
            names.add(_canonical_name(str(ingredient.get("name") or "")))
    return {item for item in names if item}


def _canonical_name(value: str) -> str:
    clean = _normalized_name(value)
    return LOCAL_NAME_ALIASES.get(clean, clean)


def _condition_key(value: str | None) -> str:
    clean = _normalized_name(value or "")
    if clean in {"tb", "tuberculosis", "sil", "sil kasalligi"}:
        return "tb"
    if clean in {"hypertension", "gipertoniya", "qon bosimi", "blood pressure", "high blood pressure"}:
        return "hypertension"
    if clean in {"diabetes", "qandli diabet", "diabet"}:
        return "diabetes"
    if "pressure" in clean or "bosim" in clean:
        return "blood_pressure"
    return clean


def _condition_names_from_medications(medications: list[Medication]) -> set[str]:
    return {_condition_key(med.disease) for med in medications if med.disease}


def _condition_names_from_profile(clinical_profile: dict) -> set[str]:
    return {_condition_key(item) for item in clinical_profile.get("conditions") or [] if item}


def _matches_allergy(medication_signals: set[str], allergies: set[str]) -> bool:
    medication_signals = _expand_allergy_terms(medication_signals)
    allergies = _expand_allergy_terms(allergies)
    for allergy in allergies:
        if not allergy:
            continue
        if allergy in medication_signals or any(allergy in signal or signal in allergy for signal in medication_signals):
            return True
    return False


def _expand_allergy_terms(values: set[str]) -> set[str]:
    expanded = set(values)
    for value in list(values):
        for group in ALLERGY_CROSS_REACTIVITY_GROUPS:
            if value in group or any(value in item or item in value for item in group):
                expanded.update(group)
    return expanded


def _has_any(values: set[str], targets: set[str]) -> bool:
    return any(target in values or any(target in value for value in values) for target in targets)


def _context_flag(
    severity: str,
    medication: Medication,
    issue: str,
    patient_action: str,
    doctor_question: str,
    *,
    related: list[Medication] | None = None,
    patient_context: str,
    evidence_source: str,
) -> dict:
    related_medications = related or [medication]
    return {
        "severity": severity,
        "medication_id": medication.id,
        "medication_name": medication.name,
        "related_medications": list(dict.fromkeys(med.name for med in related_medications)),
        "patient_context": patient_context,
        "issue": issue,
        "patient_action": patient_action,
        "doctor_question": doctor_question,
        "evidence_source": evidence_source,
    }


def _dedupe_context_flags(flags: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for flag in flags:
        key = (flag["severity"], flag["medication_name"], flag["issue"])
        if key in seen:
            continue
        seen.add(key)
        result.append(flag)
    priority = {"urgent": 0, "caution": 1, "review": 2}
    return sorted(result, key=lambda item: (priority.get(str(item["severity"]), 3), str(item["medication_name"]).lower()))


def _context_flags_level(flags: list[dict]) -> str:
    severities = {str(flag.get("severity") or "") for flag in flags}
    if "urgent" in severities:
        return "urgent"
    if "caution" in severities:
        return "caution"
    if "review" in severities:
        return "review"
    return "ok"


def _candidate_related_context_flags(flags: list[dict], candidate: CandidateMedication) -> list[dict]:
    candidate_names = {
        _canonical_name(candidate.name),
        _normalized_name(candidate.name),
        candidate.name.strip().lower(),
    }
    result = []
    for flag in flags:
        related_names = {_canonical_name(str(name)) for name in flag.get("related_medications") or []}
        medication_name = _canonical_name(str(flag.get("medication_name") or ""))
        if flag.get("medication_id") == candidate.id or medication_name in candidate_names or related_names & candidate_names:
            result.append(flag)
    return result


def _candidate_related_interactions(interactions: list[dict], candidate: CandidateMedication) -> list[dict]:
    candidate_names = {
        _canonical_name(candidate.name),
        _normalized_name(candidate.name),
        candidate.name.strip().lower(),
    }
    result = []
    for interaction in interactions:
        medication_names = {_canonical_name(str(name)) for name in interaction.get("medications") or []}
        if medication_names & candidate_names:
            result.append(interaction)
    return result


def _schedule_advisor(medications: list[Medication], language: str = "uz") -> dict:
    rules = []
    knowledge_by_id: dict[int, dict] = {}
    for medication in medications:
        times = parse_medication_times(medication.times)
        knowledge = medication_snapshot_for_analysis(
            medication,
            language=language,
            doses_per_day=len(times),
        ) or get_drug_knowledge(
            medication.name,
            medication.dosage,
            language=language,
            include_label=False,
            doses_per_day=len(times),
        )
        knowledge_by_id[medication.id] = knowledge
        administration = knowledge["administration_review"]
        rules.append(
            {
                "medication_id": medication.id,
                "medication_name": medication.name,
                "dosage": medication.dosage,
                "times": times,
                "meal_timing": administration["meal_timing"],
                "timing_message": administration["timing_message"],
                "daily_dose_level": knowledge["daily_dose_review"]["level"],
                "daily_dose_message": knowledge["daily_dose_review"]["message"],
                "doctor_questions": _dedupe(
                    [
                        *administration.get("questions_for_doctor", []),
                        *knowledge.get("questions_for_doctor", []),
                    ]
                )[:3],
                "source": administration["source"],
            }
        )

    by_time: dict[str, list[Medication]] = defaultdict(list)
    for medication in medications:
        for time in parse_medication_times(medication.times):
            by_time[time].append(medication)

    time_blocks = []
    for time, block_medications in sorted(by_time.items()):
        issues: list[str] = []
        questions: list[str] = []
        meal_modes = {
            str(knowledge_by_id[med.id]["administration_review"]["meal_timing"])
            for med in block_medications
            if med.id in knowledge_by_id
        }
        names = [med.name for med in block_medications]
        has_empty_stomach = bool({"empty_stomach", "verify_empty_stomach"} & meal_modes)
        has_food_timing = bool({"with_meals", "with_food_if_upset_stomach"} & meal_modes)

        if len(block_medications) >= 3:
            issues.append(f"{time} da {len(block_medications)} ta dori jamlangan: {', '.join(names[:4])}. Bu bemor uchun chalkashuv va missed-dose xavfini oshiradi.")
            questions.append(f"{time} dagi dorilarni bir vaqtda ichish shartmi yoki jadvalni soddalashtirish mumkinmi?")
        if has_empty_stomach and has_food_timing:
            issues.append("Bu blokda ovqatdan alohida ichilishi kerak bo'lishi mumkin bo'lgan dori va ovqat bilan bog'lanadigan dori birga turibdi.")
            questions.append("Och qoringa ichiladigan va ovqat bilan ichiladigan dorilar orasiga qanday xavfsiz interval qo'yish kerak?")
        elif has_empty_stomach and len(block_medications) > 1:
            issues.append("Bu vaqtda och qoringa qabul tartibi bo'lishi mumkin bo'lgan dori boshqa dorilar bilan birga turibdi; interval shifokor/farmatsevt bilan tasdiqlansin.")
            questions.append("Bu dorilarni bir vaqtda ichsam bo'ladimi yoki och qoringa qabul uchun alohida vaqt kerakmi?")

        if any(knowledge_by_id[med.id]["daily_dose_review"]["level"] in {"review", "caution"} for med in block_medications if med.id in knowledge_by_id):
            issues.append("Bu blokda kunlik doza sanity-check bo'yicha tekshirish signali bor.")
            questions.append("Kunlik umumiy doza mening yoshim/holatim uchun xavfsizmi?")

        if not issues and len(block_medications) == 1:
            level = "ok"
        elif any("ovqat" in issue or "och qoringa" in issue for issue in issues):
            level = "caution"
        elif issues:
            level = "review"
        else:
            level = "ok"

        time_blocks.append(
            {
                "time": time,
                "medications": [
                    {
                        "id": med.id,
                        "name": med.name,
                        "dosage": med.dosage,
                        "meal_timing": knowledge_by_id[med.id]["administration_review"]["meal_timing"],
                    }
                    for med in block_medications
                    if med.id in knowledge_by_id
                ],
                "level": level,
                "issues": issues,
                "doctor_questions": _dedupe(questions)[:3],
                "patient_action": _time_block_action(level),
            }
        )

    timing_gap_rules = _timing_gap_rules(medications, knowledge_by_id)
    optimization_steps = _schedule_optimization_steps(time_blocks, rules, timing_gap_rules)
    levels = {block["level"] for block in time_blocks}
    gap_levels = {rule["severity"] for rule in timing_gap_rules}
    safety_level = "caution" if "caution" in levels or "caution" in gap_levels else "review" if "review" in levels or "review" in gap_levels else "ok"
    return {
        "safety_level": safety_level,
        "time_blocks": time_blocks,
        "medication_rules": rules,
        "timing_gap_rules": timing_gap_rules,
        "optimization_steps": optimization_steps,
        "patient_message": _schedule_patient_message(safety_level),
    }


def _time_block_action(level: str) -> str:
    if level == "caution":
        return "Jadvalni o'zingizcha surmang; shu blokni shifokor yoki farmatsevt bilan interval bo'yicha tasdiqlang."
    if level == "review":
        return "Bu vaqt blokini soddalashtirish mumkinmi deb so'rang; hozircha retsept bo'yicha davom eting."
    return "Bu vaqt bloki oddiy ko'rinyapti; retsept bo'yicha davom eting."


def _schedule_optimization_steps(time_blocks: list[dict], rules: list[dict], timing_gap_rules: list[dict] | None = None) -> list[str]:
    steps = []
    for block in time_blocks:
        if block["level"] != "ok" and block["issues"]:
            steps.append(f"{block['time']} bloki: {block['issues'][0]}")
    for gap_rule in timing_gap_rules or []:
        steps.append(gap_rule["issue"])
    for rule in rules:
        if rule["meal_timing"] in {"empty_stomach", "verify_empty_stomach", "with_meals"}:
            steps.append(f"{rule['medication_name']}: {rule['timing_message']}")
        if rule["daily_dose_level"] in {"review", "caution"}:
            steps.append(f"{rule['medication_name']}: {rule['daily_dose_message']}")
    if not steps:
        steps.append("Jadvalda katta vaqt-oraliq signali ko'rinmadi. Yangi dori qo'shilsa, saqlashdan oldin safety check qiling.")
    return _dedupe(steps)[:6]


def _timing_gap_rules(medications: list[Medication], knowledge_by_id: dict[int, dict]) -> list[dict]:
    signals_by_id = {
        medication.id: _medication_signal_names(medication, knowledge_by_id.get(medication.id))
        for medication in medications
    }
    rules: list[dict] = []

    for primary in medications:
        primary_signals = signals_by_id[primary.id]
        for secondary in medications:
            if primary.id == secondary.id:
                continue
            secondary_signals = signals_by_id[secondary.id]
            if _has_any(primary_signals, LEVOTHYROXINE_NAMES) and _has_any(secondary_signals, MINERAL_BINDER_NAMES):
                gap = _minimum_gap_minutes(parse_medication_times(primary.times), parse_medication_times(secondary.times))
                if gap is not None and gap < 240:
                    rules.append(
                        _timing_gap_rule(
                            "caution",
                            [primary.name, secondary.name],
                            f"{primary.name} va {secondary.name} orasida taxminan {gap} daqiqa bor; levothyroxine calcium/iron/antacid/mineral bilan 4 soat interval talab qilishi mumkin.",
                            "Jadvalni o'zingizcha o'zgartirmang, lekin farmatsevt/shifokordan 4 soat intervalni tasdiqlang.",
                            "Levothyroxine va calcium/iron/antacid/mineral orasiga 4 soat interval qo'yishim kerakmi?",
                            "MedlinePlus levothyroxine patient instructions; verify clinically",
                            gap,
                            240,
                        )
                    )
            if _has_any(primary_signals, FLUOROQUINOLONE_NAMES) and _has_any(secondary_signals, MINERAL_BINDER_NAMES):
                gap_issue = _fluoroquinolone_gap_issue(primary, secondary)
                if gap_issue:
                    rules.append(gap_issue)
            if _has_any(primary_signals, TETRACYCLINE_NAMES) and _has_any(secondary_signals, MINERAL_BINDER_NAMES):
                gap = _minimum_gap_minutes(parse_medication_times(primary.times), parse_medication_times(secondary.times))
                if gap is not None and gap < 180:
                    rules.append(
                        _timing_gap_rule(
                            "review",
                            [primary.name, secondary.name],
                            f"{primary.name} va {secondary.name} juda yaqin ({gap} daqiqa); tetracycline/doxycycline mineral/antacid bilan so'rilish muammosi berishi mumkin.",
                            "Farmatsevt yoki shifokordan aniq interval so'rang; dorini o'zingizcha to'xtatmang.",
                            "Doxycycline/tetracycline va mineral/antacid orasidagi interval qancha bo'lishi kerak?",
                            "MedlinePlus/DailyMed tetracycline-class administration warnings; verify clinically",
                            gap,
                            180,
                        )
                    )

    for medication in medications:
        signals = signals_by_id[medication.id]
        if not _has_any(signals, BISPHOSPHONATE_NAMES):
            continue
        medication_times = set(parse_medication_times(medication.times))
        for other in medications:
            if other.id == medication.id:
                continue
            overlap = sorted(medication_times & set(parse_medication_times(other.times)))
            if not overlap:
                continue
            rules.append(
                _timing_gap_rule(
                    "caution",
                    [medication.name, other.name],
                    f"{medication.name} {', '.join(overlap)} da boshqa dori bilan bir blokda turibdi; alendronate odatda boshqa dori/ovqatdan kamida 30 daqiqa oldin alohida ichiladi.",
                    "Bu blokni farmatsevt/shifokor bilan tekshiring; hozircha retseptdagi rejani o'zingizcha o'zgartirmang.",
                    "Alendronatni boshqa dorilarimdan kamida 30 daqiqa oldin alohida ichishim kerakmi?",
                    "MedlinePlus alendronate patient instructions; verify clinically",
                    0,
                    30,
                )
            )

    return _dedupe_timing_gap_rules(rules)[:8]


def _fluoroquinolone_gap_issue(primary: Medication, secondary: Medication) -> dict | None:
    antibiotic_times = _times_to_minutes(parse_medication_times(primary.times))
    binder_times = _times_to_minutes(parse_medication_times(secondary.times))
    if not antibiotic_times or not binder_times:
        return None
    worst_gap = 1440
    for antibiotic_time in antibiotic_times:
        for binder_time in binder_times:
            binder_after_antibiotic = (binder_time - antibiotic_time) % 1440
            antibiotic_after_binder = (antibiotic_time - binder_time) % 1440
            worst_gap = min(worst_gap, binder_after_antibiotic, antibiotic_after_binder)
            if binder_after_antibiotic < 120 or antibiotic_after_binder < 360:
                return _timing_gap_rule(
                    "caution",
                    [primary.name, secondary.name],
                    f"{primary.name} va {secondary.name} orasidagi interval yetarli ko'rinmayapti; ciprofloxacin mineral/antacid/sucralfate guruhidan 2 soat oldin yoki 6 soat keyin bo'lishi kerak bo'lishi mumkin.",
                    "Ciprofloxacin jadvalini farmatsevt/shifokor bilan interval bo'yicha tasdiqlang.",
                    "Ciprofloxacin va mineral/antacid/sucralfate orasiga 2 soat oldin yoki 6 soat keyin qoidasi kerakmi?",
                    "MedlinePlus ciprofloxacin patient instructions; verify clinically",
                    worst_gap,
                    360,
                )
    return None


def _timing_gap_rule(
    severity: str,
    medications: list[str],
    issue: str,
    patient_action: str,
    doctor_question: str,
    evidence_source: str,
    observed_gap_minutes: int | None,
    suggested_gap_minutes: int,
) -> dict:
    return {
        "severity": severity,
        "medications": medications,
        "issue": issue,
        "patient_action": patient_action,
        "doctor_question": doctor_question,
        "evidence_source": evidence_source,
        "observed_gap_minutes": observed_gap_minutes,
        "suggested_gap_minutes": suggested_gap_minutes,
    }


def _dedupe_timing_gap_rules(rules: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for rule in rules:
        key = (tuple(sorted(rule["medications"])), rule["suggested_gap_minutes"], rule["issue"])
        if key in seen:
            continue
        seen.add(key)
        result.append(rule)
    priority = {"caution": 0, "review": 1}
    return sorted(result, key=lambda item: (priority.get(str(item["severity"]), 2), int(item.get("observed_gap_minutes") or 9999)))


def _minimum_gap_minutes(left_times: list[str], right_times: list[str]) -> int | None:
    left = _times_to_minutes(left_times)
    right = _times_to_minutes(right_times)
    if not left or not right:
        return None
    gaps = []
    for left_time in left:
        for right_time in right:
            raw = abs(left_time - right_time)
            gaps.append(min(raw, 1440 - raw))
    return min(gaps) if gaps else None


def _times_to_minutes(times: list[str]) -> list[int]:
    result = []
    for item in times:
        try:
            hours, minutes = item.split(":", 1)
            result.append(int(hours) * 60 + int(minutes))
        except (ValueError, TypeError):
            continue
    return result


def _schedule_patient_message(level: str) -> str:
    if level == "caution":
        return "Jadvalda ovqat/och qoringa qabul yoki vaqt oralig'i bo'yicha tasdiqlash kerak bo'lgan blok bor."
    if level == "review":
        return "Jadvalda soddalashtirish yoki bir vaqtda ichish bo'yicha shifokorga savol beriladigan joy bor."
    return "Jadval hozircha sodda ko'rinyapti; dorilarni retsept bo'yicha davom ettiring."


def _recommendation_level(review: dict) -> str:
    severities = {str(item.get("severity") or "") for item in review.get("potential_interactions", [])}
    if "urgent" in severities:
        return "urgent"
    if "caution" in severities:
        return "caution"
    if "review" in severities or review.get("timing_suggestions"):
        return "review"
    return "ok"


def _highest_recommendation_level(current: str, incoming: str) -> str:
    order = {"ok": 0, "unknown": 0, "review": 1, "caution": 2, "urgent": 3}
    return incoming if order.get(incoming, 0) > order.get(current, 0) else current


def _candidate_patient_message(candidate: CandidateMedication, review_required: bool, level: str) -> str:
    if not review_required:
        return f"{candidate.name} uchun hozircha katta signal ko'rinmadi. Baribir retsept bo'yicha va shifokor aytgan tartibda iching."
    if level in {"urgent", "caution"}:
        return f"{candidate.name} bo'yicha ehtiyotkorlik signali bor. Saqlashdan oldin shifokor yoki farmatsevt bilan tasdiqlash kerak."
    return f"{candidate.name} jadvalga qo'shilsa, tekshirish kerak bo'lgan joylar bor. Dorini o'zingizcha boshlamang, savollarni shifokorga ko'rsating."


def _curated_pair_flag(left: Medication, left_name: str, right: Medication, right_name: str) -> dict | None:
    pair = f"{left_name} {right_name}"
    med_names = [left.name, right.name]
    if _has(pair, ["rifamp", "rifampitsin"]) and _has(pair, ["isoniazid", "izoniazid"]):
        return _flag(med_names, "review", "TB dorilarida jigar bilan bog'liq monitoring muhim bo'lishi mumkin.", "Jigar belgilarini kuzating; sariqlik, kuchli holsizlik yoki qorin og'rig'i bo'lsa shifokorga murojaat qiling.", "Bu kombinatsiyada monitoring va vaqt tartibi qanday bo'lishi kerak?")
    if _has(pair, ["rifamp", "rifampitsin"]) and _has(pair, ["rivaroxaban", "xarelto", "apixaban", "eliquis", "dabigatran", "pradaxa", "warfarin"]):
        return _flag(
            med_names,
            "urgent",
            "Rifampin/rifampitsin qon suyultiruvchi dorilar bilan muhim ta'sirlashuv berishi mumkin; ayrim DOAC dorilarda label birga qo'llashdan qochishni aytadi.",
            "Bu kombinatsiyani o'zingizcha boshlamang; shifokor yoki farmatsevt bilan zudlik bilan tasdiqlang.",
            "Rifampin bilan bu qon suyultiruvchi dori o'rniga alternativ reja kerakmi?",
        )
    if _has(pair, ["rifamp", "rifampitsin"]) and _has(pair, list(HORMONAL_CONTRACEPTIVES)):
        return _flag(
            med_names,
            "caution",
            "Rifampin/rifampitsin hormonal kontratsepsiya samaradorligini pasaytirishi mumkin.",
            "Homiladorlikdan himoyalanish rejasini shifokor/farmatsevt bilan tasdiqlang; dorini o'zingizcha to'xtatmang.",
            "Rifampin bilan hormonal kontratsepsiya o'rniga yoki yoniga qanday himoya kerak?",
        )
    if _has(pair, list(HIGH_RISK_STATINS)) and _has(pair, list(CYP3A_MACROLIDES)):
        return _flag(
            med_names,
            "urgent",
            "Simvastatin/lovastatin clarithromycin yoki erythromycin bilan birga mushak shikastlanishi/rabdomioliz xavfi bo'yicha muhim interaction bo'lishi mumkin.",
            "Bu kombinatsiyani o'zingizcha boshlamang; antibiotik/statin rejasini bugunoq shifokor yoki farmatsevt bilan tasdiqlang.",
            "Bu antibiotik kursida statinni vaqtincha to'xtatish yoki almashtirish kerakmi?",
        )
    if _has(pair, list(MODERATE_RISK_STATINS)) and _has(pair, list(CYP3A_MACROLIDES)):
        return _flag(
            med_names,
            "caution",
            "Atorvastatin clarithromycin yoki erythromycin bilan birga bo'lsa mushak belgilarini kuzatish va doza/reja tekshiruvi kerak bo'lishi mumkin.",
            "Mushak og'rig'i, kuchsizlik yoki siydik rangi o'zgarsa tez xabar bering; kombinatsiyani shifokor/farmatsevt bilan tasdiqlang.",
            "Atorvastatin bilan bu antibiotik birga xavfsizmi yoki doza/reja o'zgaradimi?",
        )
    if _has(pair, ["simvastatin"]) and _has(pair, list(CALCIUM_CHANNEL_BLOCKER_NAMES)):
        return _flag(
            med_names,
            "caution",
            "Simvastatin amlodipine bilan birga bo'lsa statin doza chegarasi va mushak belgilarini tekshirish kerak bo'lishi mumkin.",
            "Mushak og'rig'i, kuchsizlik yoki siydik rangi qorayishi bo'lsa xabar bering; kombinatsiyani shifokor/farmatsevt bilan tasdiqlang.",
            "Simvastatin va amlodipine birga bo'lsa statin dozasi yoki alternativani o'zgartirish kerakmi?",
        )
    if _has(pair, list(CEPHALOSPORIN_NAMES | CYP3A_MACROLIDES | FLUOROQUINOLONE_NAMES | METRONIDAZOLE_NAMES)) and _has(pair, ["warfarin"]):
        return _flag(
            med_names,
            "review",
            "Antibiotik warfarin bilan birga bo'lsa INR/qon ketish belgilarini monitoring qilish kerak bo'lishi mumkin.",
            "Burun/qon ketishi, qora najas, noodatiy ko'karish bo'lsa shifokorga xabar bering; INR monitoringini so'rang.",
            "Bu antibiotik kursida warfarin INR monitoringi yoki doza/reja tekshiruvi kerakmi?",
        )
    if _has(pair, list(POTASSIUM_SUPPLEMENT_NAMES)) and _has(pair, ["spironolactone"]):
        return _flag(
            med_names,
            "caution",
            "Potassium supplement spironolactone bilan birga bo'lsa qonda kaliy oshishi xavfi bo'yicha tekshiruv kerak.",
            "Bu kombinatsiyani shifokor/farmatsevt bilan tasdiqlang; kaliy va buyrak tahlili kerak bo'lishi mumkin.",
            "Potassium supplement va spironolactone birga xavfsizmi?",
        )
    if _has(pair, list(ACE_ARB_NAMES)) and _has(pair, list(POTASSIUM_RAISING_NAMES)):
        return _flag(
            med_names,
            "caution",
            "ACE/ARB qon bosimi dorisi potassiumni oshiruvchi dori yoki potassium supplement bilan birga bo'lsa kaliy monitoringi kerak bo'lishi mumkin.",
            "Kaliy qo'shimchasi yoki spironolactone bilan birga qabul qilishni shifokor/farmatsevtga ko'rsating.",
            "Bu kombinatsiyada kaliy va buyrak funksiyasi monitoringi kerakmi?",
        )
    if _has(pair, list(NSAIDS)) and _has(pair, list(ACE_ARB_NAMES)):
        return _flag(
            med_names,
            "review",
            "NSAID og'riq qoldiruvchi va ACE/ARB qon bosimi dorisi birga bo'lsa buyrak/qon bosimi monitoringi bo'yicha savol tug'iladi.",
            "Muntazam birga qabul qilishdan oldin shifokor yoki farmatsevt bilan tasdiqlang.",
            "NSAID va qon bosimi dorisini birga ichsam, buyrak yoki bosim monitoringi kerakmi?",
        )
    if _has(pair, ["aspirin"]) and _has(pair, ["warfarin", "clopidogrel", "ibuprofen", "naproxen", "diclofenac"]):
        return _flag(med_names, "caution", "Qon ketish yoki oshqozon bezovtaligi riski bo'yicha tekshiruv kerak.", "O'zingizcha birga ichishni boshlamang; shifokor/farmatsevt bilan tasdiqlang.", "Bu dorilar birga xavfsizmi va qaysi belgilarni kuzatish kerak?")
    if _has(pair, ["ibuprofen", "naproxen", "diclofenac"]) and sum(_has(name, ["ibuprofen", "naproxen", "diclofenac"]) for name in [left_name, right_name]) == 2:
        return _flag(med_names, "review", "Bir xil guruhdagi og'riq qoldiruvchilar takrorlanishi mumkin.", "Dublikat bo'lishi mumkin; farmatsevtga ko'rsating.", "Ikkala og'riq qoldiruvchini birga ichish kerakmi?")
    if _has(pair, list(METAMIZOLE_NAMES)) and _has(pair, list(NSAIDS | ANTICOAGULANTS)):
        return _flag(
            med_names,
            "review",
            "Analgin/metamizole boshqa og'riq qoldiruvchi yoki qon suyultiruvchi dori bilan birga bo'lsa dublikat/risk tekshiruvi kerak.",
            "Og'riq qoldiruvchilarni o'zingizcha qo'shib ichmang; qaysi birini va qancha muddat ichishni farmatsevt/shifokor bilan tasdiqlang.",
            "Analgin/metamizole bu dori bilan birga xavfsizmi yoki alternativ kerakmi?",
        )
    if _has(pair, ["metformin"]) and _has(pair, ["insulin", "glibenclamide", "glyburide", "gliclazide"]):
        return _flag(med_names, "review", "Qand miqdori pasayishi belgilarini kuzatish bo'yicha tekshiruv kerak.", "Qaltirash, terlash, kuchli ochlik bo'lsa shifokor aytgan rejaga amal qiling.", "Qand tushib ketish xavfini qanday kuzatish kerak?")
    if _has(pair, list(BETA_BLOCKER_NAMES)) and _has(pair, list(DIABETES_MEDICATION_NAMES)):
        return _flag(
            med_names,
            "review",
            "Beta-blocker diabet dorilari bilan birga bo'lsa qand tushib ketish belgilarini sezish qiyinlashishi mumkin.",
            "Qand monitoringini shifokor aytgan rejada davom ettiring va noodatiy holsizlik/terlashni kuzating.",
            "Beta-blocker qand tushib ketish belgilarini yashirishi mumkinmi va monitoring qanday bo'lishi kerak?",
        )
    return None


def _flag(medications: list[str], severity: str, issue: str, action: str, question: str) -> dict:
    return {
        "severity": severity,
        "medications": medications,
        "issue": issue,
        "patient_action": action,
        "doctor_question": question,
        "evidence_source": "Curated MVP safety flag; verify clinically",
    }


def _ai_review(context: dict, deterministic: dict, language: str) -> dict | None:
    llm = get_llm_service()
    if not llm.api_key or not llm.model:
        return None
    prompt = (
        "Return JSON only. You are a medication adherence safety reviewer for a patient app.\n"
        "Do NOT diagnose, prescribe, change doses, or claim certainty. Flag items to review with a doctor/pharmacist.\n"
        "Use the patient's medication list, timing, and adherence logs. Keep text in Uzbek Latin.\n"
        'Schema: {"potential_interactions":[{"severity":"review|caution|urgent","medications":[str],"issue":str,"patient_action":str,"doctor_question":str,"evidence_source":str}],'
        '"timing_suggestions":[str],"adherence_insights":[str],"questions_for_doctor":[str],"patient_message":str}\n'
        f"Patient context JSON:\n{json.dumps(context, ensure_ascii=False)}\n"
        f"Local pre-check JSON:\n{json.dumps(deterministic, ensure_ascii=False)}"
    )
    try:
        response = (llm.json_model or llm.model).generate_content(prompt)
        return _load_json_object(response.text)
    except Exception as exc:
        logger.warning("Medication intelligence AI review failed: %s", exc)
        return None


def _merge_reviews(base: dict, ai: dict | None) -> dict:
    if not ai:
        return base
    return {
        "potential_interactions": [*_as_list(base.get("potential_interactions")), *_as_list(ai.get("potential_interactions"))],
        "timing_suggestions": _dedupe([*_as_list(base.get("timing_suggestions")), *_as_list(ai.get("timing_suggestions"))]),
        "adherence_insights": _dedupe([*_as_list(base.get("adherence_insights")), *_as_list(ai.get("adherence_insights"))]),
        "questions_for_doctor": _dedupe([*_as_list(base.get("questions_for_doctor")), *_as_list(ai.get("questions_for_doctor"))]),
        "patient_message": str(ai.get("patient_message") or base.get("patient_message") or ""),
    }


def _schedule_complexity(medications: list[Medication]) -> dict:
    times = sorted({time for med in medications for time in parse_medication_times(med.times)})
    daily_doses = sum(len(parse_medication_times(med.times)) for med in medications)
    return {
        "active_medications": len(medications),
        "daily_doses": daily_doses,
        "unique_times": times,
        "level": "high" if daily_doses >= 5 or len(times) >= 4 else "medium" if daily_doses >= 3 else "low",
    }


def _normalize_medications(medications: list[Medication], language: str) -> list[dict]:
    normalized = []
    for medication in medications:
        times = parse_medication_times(medication.times)
        knowledge = medication_snapshot_for_analysis(
            medication,
            language=language,
            doses_per_day=len(times),
        ) or get_drug_knowledge(
            medication.name,
            medication.dosage,
            language=language,
            include_label=False,
            doses_per_day=len(times),
        )
        normalized.append(
            {
                "id": medication.id,
                "name": medication.name,
                "dosage": medication.dosage,
                "times": times,
                "doses_per_day": len(times),
                "rxcui": knowledge["rxcui"],
                "rxnorm_name": knowledge["rxnorm_name"],
                "ingredients": knowledge["ingredients"],
                "daily_dose_review": knowledge["daily_dose_review"],
                "warnings": knowledge["warnings"],
                "source": knowledge["source"],
            }
        )
    return normalized


def _rxnorm_duplicate_active_ingredients(normalized_medications: list[dict]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for medication in normalized_medications:
        for ingredient in medication.get("ingredients") or []:
            name = str(ingredient.get("name") or "").lower().strip()
            if name:
                groups[name].append(str(medication.get("name") or "Noma'lum dori"))
    return {
        ingredient: list(dict.fromkeys(med_names))
        for ingredient, med_names in groups.items()
        if len(set(med_names)) > 1
    }


def _active_ingredient_exposure_flags(normalized_medications: list[dict]) -> tuple[list[dict], set[str]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for medication in normalized_medications:
        daily_review = medication.get("daily_dose_review") or {}
        daily_mg = daily_review.get("estimated_daily_amount_mg")
        try:
            daily_amount = float(daily_mg) if daily_mg is not None else None
        except (TypeError, ValueError):
            daily_amount = None
        for ingredient in medication.get("ingredients") or []:
            name = str(ingredient.get("name") or "").lower().strip()
            if not name:
                continue
            groups[name].append(
                {
                    "medication_name": str(medication.get("name") or "Noma'lum dori"),
                    "daily_amount_mg": daily_amount,
                    "dosage": medication.get("dosage"),
                    "doses_per_day": medication.get("doses_per_day"),
                }
            )

    flags: list[dict] = []
    covered: set[str] = set()
    for ingredient, items in groups.items():
        unique_names = list(dict.fromkeys(str(item["medication_name"]) for item in items))
        if len(unique_names) < 2:
            continue
        known_amounts = [float(item["daily_amount_mg"]) for item in items if item.get("daily_amount_mg") is not None]
        total_mg = round(sum(known_amounts), 2) if known_amounts else None
        rule = CUMULATIVE_INGREDIENT_LIMITS_MG.get(ingredient)
        if rule and total_mg is not None:
            if total_mg > rule["caution_at_mg"]:
                severity = "caution"
                issue = f"{rule['caution_message']} Hisoblangan jami: {total_mg:g}mg/kun."
            elif total_mg > rule["review_at_mg"]:
                severity = "review"
                issue = f"{rule['review_message']} Hisoblangan jami: {total_mg:g}mg/kun."
            else:
                severity = "review"
                issue = f"Bir xil faol modda takrorlanyapti: {ingredient}. Hisoblangan jami: {total_mg:g}mg/kun. Dublikat doza emasligini tasdiqlang."
        else:
            severity = "review"
            amount_text = f" Hisoblangan jami: {total_mg:g}mg/kun." if total_mg is not None else " Kunlik mg yig'indisi to'liq hisoblanmadi."
            issue = f"RxNorm bo'yicha bir xil faol modda takrorlanishi mumkin: {ingredient}.{amount_text}"

        covered.add(ingredient)
        flags.append(
            {
                "severity": severity,
                "medications": unique_names,
                "issue": issue,
                "patient_action": "Dorini o'zingizcha to'xtatmang; qutidagi tarkibni va kunlik jami dozani shifokor/farmatsevt bilan tasdiqlang.",
                "doctor_question": f"{', '.join(unique_names)} tarkibidagi {ingredient} birga kunlik limitdan oshmayaptimi?",
                "evidence_source": "RxNorm ingredient reconciliation + local cumulative daily-dose sanity thresholds; verify clinically",
            }
        )
    return flags, covered


def _duplicate_active_ingredients(names: list[tuple[Medication, str]]) -> list[list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for med, normalized in names:
        token = normalized.split()[0] if normalized else ""
        if len(token) >= 5:
            groups[token].append(med.name)
    return [items for items in groups.values() if len(items) > 1]


def _fallback_patient_message(has_flags: bool, missed: int) -> str:
    if has_flags:
        return "Dori jadvalida shifokor/farmatsevt bilan tekshirish kerak bo'lgan joylar bor. Hozircha dorilarni o'zingizcha o'zgartirmang."
    if missed:
        return "Interaction signali ko'rinmadi, lekin missed dozalar bor. Asosiy vazifa: nega o'tkazib yuborilganini aniqlash."
    return "Jadval hozircha oddiy ko'rinyapti. Keyingi doza oqimini saqlang va noaniqlik bo'lsa shifokordan tasdiqlang."


def _normalized_name(value: str) -> str:
    return "".join(ch.lower() if ch.isalnum() or ch.isspace() else " " for ch in value).strip()


def _has(value: str, needles: list[str]) -> bool:
    return any(needle in value for needle in needles)


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in items if item))
