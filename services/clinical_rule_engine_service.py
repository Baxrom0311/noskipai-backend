from __future__ import annotations

import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import SafetySignal, User
from services.adherence_service import utc_now
from services.medication_intelligence_service import analyze_medication_intelligence


SEVERITY_PRIORITY = {"urgent": 0, "critical": 0, "caution": 1, "high": 1, "review": 2, "medium": 2, "info": 3, "low": 3}
MEDICATION_SIGNAL_SOURCES = {
    "clinical_context",
    "medication_interaction",
    "schedule_advisor",
    "timing_gap_rule",
    "adherence_pattern",
}


def evaluate_patient_rules(db: Session, patient: User, *, persist: bool = False) -> dict:
    intelligence = analyze_medication_intelligence(db, patient, use_ai=False)
    live_signals = signals_from_medication_intelligence(patient, intelligence)
    live_signals = _dedupe_live_signals(live_signals)
    stored_signals = (
        _persist_signals(db, live_signals, reconcile_patient_id=patient.id, reconcile_sources=MEDICATION_SIGNAL_SOURCES)
        if persist
        else _stored_signals(db, patient.id)
    )
    return {
        "generated_at": utc_now(),
        "patient_id": patient.id,
        "live_signals": live_signals,
        "stored_signals": stored_signals,
        "summary": _summary(live_signals),
    }


def persist_signals_from_intelligence(db: Session, patient: User, intelligence: dict) -> list[dict]:
    """Persist safety signals from an already-computed medication intelligence payload."""
    signals = _dedupe_live_signals(signals_from_medication_intelligence(patient, intelligence))
    return _persist_signals(db, signals, reconcile_patient_id=patient.id, reconcile_sources=MEDICATION_SIGNAL_SOURCES)


def signals_from_medication_intelligence(patient: User, intelligence: dict) -> list[dict]:
    signals: list[dict] = []
    for flag in intelligence.get("contraindication_flags") or []:
        signals.append(
            _signal(
                patient.id,
                source="clinical_context",
                severity=flag["severity"],
                title=f"{flag['medication_name']} safety context",
                message=flag["issue"],
                action=flag["patient_action"],
                related_data=flag,
            )
        )
    for interaction in intelligence.get("potential_interactions") or []:
        medications = interaction.get("medications") or []
        medication_names = " + ".join(str(name) for name in medications if name) or "Dori kombinatsiyasi"
        action_parts = [interaction.get("patient_action")]
        if interaction.get("doctor_question"):
            action_parts.append(f"Shifokorga savol: {interaction['doctor_question']}")
        signals.append(
            _signal(
                patient.id,
                source="medication_interaction",
                severity=interaction.get("severity") or "review",
                title=_truncate_title(f"Dori interaction: {medication_names}"),
                message=interaction.get("issue") or "Dori kombinatsiyasi shifokor/farmatsevt bilan tekshirilsin.",
                action=" ".join(str(part) for part in action_parts if part).strip()
                or "Dorilarni o'zingizcha to'xtatmang yoki qo'shmang; shifokor/farmatsevt bilan tasdiqlang.",
                related_data=interaction,
            )
        )
    for block in (intelligence.get("schedule_advisor") or {}).get("time_blocks", []):
        if block.get("level") == "ok":
            continue
        signals.append(
            _signal(
                patient.id,
                source="schedule_advisor",
                severity="caution" if block.get("level") == "caution" else "review",
                title=f"{block['time']} dori bloki",
                message=(block.get("issues") or ["Jadval bloki shifokor/farmatsevt bilan tekshirilsin."])[0],
                action=block.get("patient_action") or "Jadvalni o'zingizcha o'zgartirmang.",
                related_data=block,
            )
        )
    for rule in (intelligence.get("schedule_advisor") or {}).get("timing_gap_rules", []):
        medications = rule.get("medications") or []
        medication_names = " + ".join(str(name) for name in medications if name) or "Dori intervali"
        action_parts = [rule.get("patient_action")]
        if rule.get("doctor_question"):
            action_parts.append(f"Shifokorga savol: {rule['doctor_question']}")
        signals.append(
            _signal(
                patient.id,
                source="timing_gap_rule",
                severity=rule.get("severity") or "review",
                title=_truncate_title(f"Interval risk: {medication_names}"),
                message=rule.get("issue") or "Dori vaqt oralig'i shifokor/farmatsevt bilan tekshirilsin.",
                action=" ".join(str(part) for part in action_parts if part).strip()
                or "Jadvalni o'zingizcha o'zgartirmang; intervalni shifokor/farmatsevt bilan tekshiring.",
                related_data=rule,
            )
        )
    for pattern in intelligence.get("adherence_patterns") or []:
        if pattern.get("problem_level") == "low":
            continue
        signals.append(
            _signal(
                patient.id,
                source="adherence_pattern",
                severity="caution" if pattern.get("problem_level") == "high" else "review",
                title=f"{pattern['medication_name']} adherence pattern",
                message=pattern["action_hint"],
                action="AI chat orqali sababni ajrating yoki shifokor bilan jadvalni tekshiring.",
                related_data=pattern,
            )
        )
    return signals


def _signal(patient_id: int, *, source: str, severity: str, title: str, message: str, action: str, related_data: dict) -> dict:
    rule_code = f"{source}:{_stable_hash(title, message, related_data)}"
    return {
        "id": None,
        "patient_id": patient_id,
        "rule_code": rule_code,
        "source": source,
        "severity": severity,
        "title": title,
        "message": message,
        "action": action,
        "related_data": related_data,
        "status": "active",
        "created_at": None,
    }


def _persist_signals(
    db: Session,
    signals: list[dict],
    *,
    reconcile_patient_id: int | None = None,
    reconcile_sources: set[str] | None = None,
) -> list[dict]:
    stored = []
    incoming_codes = {signal["rule_code"] for signal in signals}
    if reconcile_patient_id is not None and reconcile_sources:
        conditions = [
            SafetySignal.patient_id == reconcile_patient_id,
            SafetySignal.status == "active",
            SafetySignal.source.in_(reconcile_sources),
        ]
        if incoming_codes:
            conditions.append(SafetySignal.rule_code.not_in(incoming_codes))
        stale_signals = list(db.scalars(select(SafetySignal).where(*conditions)).all())
        for stale in stale_signals:
            stale.status = "resolved"
            stale.updated_at = utc_now()
            db.add(stale)

    for signal in signals:
        existing = db.scalar(
            select(SafetySignal).where(
                SafetySignal.patient_id == signal["patient_id"],
                SafetySignal.rule_code == signal["rule_code"],
                SafetySignal.status == "active",
            )
        )
        if existing is None:
            existing = SafetySignal(
                patient_id=signal["patient_id"],
                rule_code=signal["rule_code"],
                source=signal["source"],
                severity=signal["severity"],
                title=signal["title"],
                message=signal["message"],
                action=signal["action"],
                related_data=json.dumps(signal["related_data"], ensure_ascii=False),
                status="active",
            )
            db.add(existing)
        else:
            existing.severity = signal["severity"]
            existing.title = signal["title"]
            existing.message = signal["message"]
            existing.action = signal["action"]
            existing.related_data = json.dumps(signal["related_data"], ensure_ascii=False)
        stored.append(existing)
    db.commit()
    return [_serialize_stored_signal(item) for item in stored]


def _stored_signals(db: Session, patient_id: int) -> list[dict]:
    items = list(
        db.scalars(
            select(SafetySignal)
            .where(SafetySignal.patient_id == patient_id, SafetySignal.status == "active")
            .order_by(SafetySignal.updated_at.desc())
            .limit(30)
        ).all()
    )
    return [_serialize_stored_signal(item) for item in items]


def _serialize_stored_signal(signal: SafetySignal) -> dict:
    return {
        "id": signal.id,
        "patient_id": signal.patient_id,
        "rule_code": signal.rule_code,
        "source": signal.source,
        "severity": signal.severity,
        "title": signal.title,
        "message": signal.message,
        "action": signal.action,
        "related_data": json.loads(signal.related_data or "{}"),
        "status": signal.status,
        "created_at": signal.created_at,
    }


def _dedupe_live_signals(signals: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for signal in sorted(signals, key=lambda item: (SEVERITY_PRIORITY.get(str(item["severity"]), 9), item["title"])):
        if signal["rule_code"] in seen:
            continue
        seen.add(signal["rule_code"])
        result.append(signal)
    return result[:20]


def _stable_hash(title: str, message: str, related_data: dict) -> str:
    raw = json.dumps({"title": title, "message": message, "related": related_data}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _truncate_title(value: str, limit: int = 255) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _summary(signals: list[dict]) -> str:
    if not signals:
        return "Active safety signal yo'q."
    severe = sum(1 for item in signals if item["severity"] in {"urgent", "critical", "caution", "high"})
    return f"{len(signals)} ta live safety signal bor; {severe} tasi yuqori e'tibor talab qiladi."
