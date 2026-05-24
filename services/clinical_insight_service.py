from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from models import ChatMessage, Medication, SafetySignal, User
from services.adherence_service import compute_adherence_rate, get_recent_history, list_active_medications, summarize_doses, utc_now
from services.analytics_service import get_latest_risk_assessment
from services.llm_service import get_llm_service
from services.risk_service import get_consecutive_missed


logger = logging.getLogger(__name__)


def build_mdr_cost_calculator(db, patient: User) -> dict:
    medications = list_active_medications(db, patient.id)
    summary_30d = summarize_doses(_window_doses_safe(db, patient, 30))
    adherence_30d = float(summary_30d["adherence_rate"])
    missed_30d = int(summary_30d["missed"])
    latest_risk = get_latest_risk_assessment(db, patient.id)
    treatment_day = _treatment_day(medications)
    consecutive_missed = get_consecutive_missed(db, patient.id)

    risk_percent = 18
    risk_percent += int(max(0, 90 - adherence_30d) * 0.65)
    risk_percent += min(missed_30d * 3, 24)
    risk_percent += min(consecutive_missed * 8, 24)
    if latest_risk and latest_risk.risk_level == "high":
        risk_percent += 12
    if latest_risk and latest_risk.risk_level == "critical":
        risk_percent += 22
    risk_percent = max(5, min(risk_percent, 95))
    risk_level = "critical" if risk_percent >= 75 else "high" if risk_percent >= 55 else "medium" if risk_percent >= 30 else "low"

    remaining_days = _remaining_days(medications)
    return {
        "generated_at": _iso(utc_now()),
        "patient_id": patient.id,
        "treatment_day": treatment_day,
        "adherence_rate_30d": adherence_30d,
        "missed_doses_30d": missed_30d,
        "consecutive_missed": consecutive_missed,
        "risk_percent": risk_percent,
        "risk_level": risk_level,
        "current_course": {
            "remaining_days": remaining_days,
            "expected_outcome": "Kursni davom ettirsangiz sog'ayish ehtimoli yuqori bo'ladi.",
        },
        "mdr_scenario": {
            "duration_months": "18-24",
            "estimated_cost_usd": 7000,
            "clinic_visits": "ko'proq nazorat va uzoqroq DOTS kuzatuvi",
            "family_impact": [
                "Oila a'zolari yana tekshiruvdan o'tishi kerak bo'lishi mumkin.",
                "Ish/uy xarajatlari va klinikaga qatnov keskin oshadi.",
                "Davolanish maxfiyligini saqlash yanada qiyinlashadi.",
            ],
        },
        "patient_message": (
            f"Agar davolanish uzilib qolsa, sizda MDR-TB xavfi taxminan {risk_percent}% deb baholanmoqda. "
            "Bu tashxis emas, lekin bugungi dozani davom ettirish nima uchun muhimligini aniq ko'rsatadigan behavioral signal."
        ),
        "disclaimer": "Bu klinik tashxis emas. Raqamlar demo va bemor motivatsiyasi uchun risk-estimate sifatida beriladi.",
    }


def build_soap_note(db, patient: User) -> dict:
    medications = list_active_medications(db, patient.id)
    history = get_recent_history(db, patient.id, 30)
    latest_risk = get_latest_risk_assessment(db, patient.id)
    chats = list(
        db.scalars(
            select(ChatMessage)
            .where(ChatMessage.user_id == patient.id)
            .order_by(ChatMessage.timestamp.desc())
            .limit(12)
        ).all()
    )
    context = _soap_context(db, patient, medications, history, latest_risk, chats)
    generated = _generate_ai_soap(context, patient.language)
    note = generated or _fallback_soap(context)
    return {"generated_at": _iso(utc_now()), "patient_id": patient.id, "ai_generated": generated is not None, **note}


def _window_doses_safe(db, patient: User, days: int) -> list[dict]:
    from services.adherence_service import get_window_doses

    return get_window_doses(db, patient, days)


def _soap_context(db, patient: User, medications: list[Medication], history: list, latest_risk, chats: list[ChatMessage]) -> dict:
    statuses = {"taken": 0, "late": 0, "missed": 0, "skipped": 0}
    side_effects: list[str] = []
    for log in history:
        statuses[log.status] = statuses.get(log.status, 0) + 1
        if log.side_effects:
            side_effects.append(log.side_effects)
    negative_chats = _unique([chat.content for chat in chats if chat.role == "user" and _has_clinical_signal(chat.content)])
    # Enrich with active safety signals
    active_signals = list(
        db.scalars(
            select(SafetySignal)
            .where(SafetySignal.patient_id == patient.id, SafetySignal.status.in_(("active", "pending_info")))
            .order_by(SafetySignal.updated_at.desc())
            .limit(10)
        ).all()
    )
    safety_signal_summaries = [
        f"[{s.severity}] {s.title}: {s.message}" for s in active_signals
    ]
    return {
        "patient": {"name": patient.full_name, "age": patient.age, "gender": patient.gender},
        "medications": [f"{med.name} {med.dosage} ({med.frequency})" for med in medications],
        "adherence_rate_7d": compute_adherence_rate(db, patient.id, 7),
        "status_counts_30d": statuses,
        "side_effects": _unique(side_effects)[:5],
        "negative_chats": negative_chats[:5],
        "safety_signals": safety_signal_summaries[:5],
        "risk": {
            "level": latest_risk.risk_level if latest_risk else "low",
            "score": float(latest_risk.risk_score) if latest_risk else 0,
        },
    }


def _generate_ai_soap(context: dict, language: str) -> dict | None:
    llm = get_llm_service()
    if not llm.enabled or llm.model is None:
        return None
    prompt = (
        "Return JSON only. Generate a concise clinical SOAP note for a doctor reviewing medication adherence. "
        "Do not diagnose. Do not invent vitals/labs. Use only provided context.\n"
        f"Language: {language}\n"
        f"Context: {json.dumps(context, ensure_ascii=False)}\n"
        'Schema: {"subjective": str, "objective": str, "assessment": str, "plan": [str], "red_flags": [str]}'
    )
    try:
        response = llm.model.generate_content(prompt)
        data = _load_json(response.text)
        return {
            "subjective": str(data.get("subjective") or ""),
            "objective": str(data.get("objective") or ""),
            "assessment": str(data.get("assessment") or ""),
            "plan": [str(item) for item in (data.get("plan") or [])][:6],
            "red_flags": [str(item) for item in (data.get("red_flags") or [])][:6],
        }
    except Exception as exc:
        logger.warning("SOAP note generation failed: %s", exc)
        return None


def _fallback_soap(context: dict) -> dict:
    status_counts = context["status_counts_30d"]
    risk = context["risk"]
    meds = ", ".join(context["medications"]) or "Faol dori yo'q"
    subjective_signals = context["negative_chats"] or ["Bemor tomonidan so'nggi salbiy chat signali topilmadi."]
    side_effects = context["side_effects"] or ["Yon ta'sir qaydi yo'q."]
    safety_signals = context.get("safety_signals") or []
    objective_parts = [
        f"Dorilar: {meds}. 30 kunlik loglar: taken={status_counts.get('taken', 0)}, "
        f"late={status_counts.get('late', 0)}, missed={status_counts.get('missed', 0)}. "
        f"Yon ta'sirlar: {'; '.join(side_effects[:3])}",
    ]
    if safety_signals:
        objective_parts.append(f"Aktiv safety signallar: {'; '.join(safety_signals[:3])}")
    red_flags = ["Ketma-ket missed-dose", "Davolanishni to'xtatish niyati", "Kuchli yon ta'sir signali"]
    if safety_signals:
        red_flags = [s.split("] ", 1)[-1].split(":")[0] for s in safety_signals[:3]] + red_flags[:1]
    return {
        "subjective": " / ".join(subjective_signals[:3]),
        "objective": " ".join(objective_parts),
        "assessment": f"Adherence risk: {risk['level']} ({risk['score']:.0f}/100). Asosiy ehtimoliy muammo: missed-dose yoki davolanish charchog'i.",
        "plan": [
            "Bemor bilan 24-48 soat ichida qisqa follow-up qiling.",
            "Yon ta'sir bo'lsa, simptom turi va og'irligini aniqlang.",
            "Family support va Visual DOT/Pill Audit signalini tekshiring.",
        ],
        "red_flags": red_flags[:6],
    }


def _treatment_day(medications: list[Medication]) -> int:
    if not medications:
        return 0
    earliest = min(med.start_date for med in medications)
    return max((utc_now().date() - earliest).days + 1, 0)


def _remaining_days(medications: list[Medication]) -> int | None:
    end_dates = [med.end_date for med in medications if med.end_date is not None]
    if not end_dates:
        return None
    return max((max(end_dates) - utc_now().date()).days, 0)


def _has_clinical_signal(text: str) -> bool:
    lowered = text.lower()
    return any(token in lowered for token in ["to'xtat", "charch", "yomon", "og'ri", "unut", "pul", "uyat", "stop", "tired", "pain"])


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        normalized = item.strip()
        key = normalized.lower()
        if not normalized or key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def _load_json(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("```")[1].replace("json", "", 1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end >= start:
        cleaned = cleaned[start : end + 1]
    loaded = json.loads(cleaned)
    return loaded if isinstance(loaded, dict) else {}


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
