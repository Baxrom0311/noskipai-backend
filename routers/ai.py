from __future__ import annotations

import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from dependencies import DbSession, require_role
from models import AIFeedback, DoctorReview, Medication, SafetySignal
from response_utils import utc_iso
from schemas.ai import (
    AIFeedbackRequest,
    ChatImageRequest,
    ChatRequest,
    CheckInRequest,
    ImageAnalysisRequest,
    MedicationPhotoVerificationRequest,
    MedicationSafetyCheckRequest,
)
from schemas.voice import VoiceChatRequest
from services.chat_support_service import get_chat_history, process_check_in, process_patient_chat, save_chat_message
from services.clinical_insight_service import build_mdr_cost_calculator
from services.rate_limiter import ai_chat_limiter
from services.clinical_rule_engine_service import persist_signals_from_intelligence
from services.drug_knowledge_service import get_drug_knowledge, search_drugs
from services.llm_service import get_llm_service
from services.medication_intelligence_service import analyze_candidate_medication, analyze_medication_intelligence
from services.voice_service import get_voice_service
from utils.image import decode_image_payload as _decode_image_payload


router = APIRouter(prefix="/ai", tags=["AI"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


def _decode_audio_payload(audio_base64: str) -> bytes:
    raw = audio_base64.strip()
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        audio_bytes = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise _http_error(status.HTTP_400_BAD_REQUEST, "INVALID_AUDIO", "Audio base64 formati noto'g'ri")
    if len(audio_bytes) > 12_000_000:
        raise _http_error(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "AUDIO_TOO_LARGE", "Audio hajmi 12MB dan oshmasin")
    return audio_bytes


def _chat_image_reply(prescription: dict, cards: list[dict], language: str) -> str:
    count = len(cards)
    warnings = prescription.get("warnings") or []
    if count == 0:
        if language == "ru":
            return "Фото принято, но лекарство не удалось уверенно распознать. Сделайте более чёткое фото коробки или рецепта."
        if language == "en":
            return "I received the image, but could not confidently detect a medication. Please upload a clearer photo of the package or prescription."
        return "Rasm qabul qilindi, lekin dori nomi aniq topilmadi. Quti yoki retseptni yanada tiniqroq rasmga olib yuboring."

    first = cards[0]
    suggestion = first["suggestion"]
    knowledge = first["drug_knowledge"]
    name = suggestion.get("name") or "dori"
    ingredients = ", ".join(item.get("name") for item in knowledge.get("ingredients", []) if item.get("name"))
    dose_message = (knowledge.get("daily_dose_review") or {}).get("message") or (knowledge.get("dose_review") or {}).get("message") or ""
    warning_text = f" Ogohlantirish: {warnings[0]}" if warnings else ""
    if language == "ru":
        return f"Я нашёл {count} лекарств(а) на изображении. Первое: {name}. Состав: {ingredients or 'требует уточнения'}. {dose_message}{warning_text}"
    if language == "en":
        return f"I found {count} medication(s) in the image. First: {name}. Ingredients: {ingredients or 'needs confirmation'}. {dose_message}{warning_text}"
    return f"Rasmda {count} ta dori topildi. Birinchisi: {name}. Tarkibi/faol modda: {ingredients or 'aniqlashtirish kerak'}. {dose_message}{warning_text}"


@router.post("/chat")
def chat(payload: ChatRequest, db: DbSession, current_user=Depends(require_role("patient"))):
    """Process an empathetic AI chat message and store the conversation."""
    ai_chat_limiter.check(current_user.id)
    return {"data": process_patient_chat(db, current_user, payload.message)}


@router.post("/chat-image")
def chat_image(payload: ChatImageRequest, db: DbSession, current_user=Depends(require_role("patient"))):
    """Analyze a prescription/medicine image inside AI chat and return official-data cards."""
    ai_chat_limiter.check(current_user.id)
    image_bytes = _decode_image_payload(payload.image_base64)
    llm = get_llm_service()
    prescription = llm.read_prescription_image(
        image_bytes=image_bytes,
        mime_type=payload.mime_type,
        language=current_user.language,
    )
    cards = []
    risk_flag = False
    for suggestion in (prescription.get("medications") or [])[:5]:
        name = str(suggestion.get("name") or "").strip()
        if not name:
            continue
        dosage = str(suggestion.get("dosage") or "").strip()
        times = suggestion.get("times") or []
        knowledge = get_drug_knowledge(
            name,
            dosage or None,
            language=current_user.language,
            doses_per_day=len(times) if times else None,
        )
        safety = None
        if dosage:
            safety = analyze_candidate_medication(
                db,
                current_user,
                {
                    "name": name,
                    "dosage": dosage,
                    "frequency": suggestion.get("frequency"),
                    "times": times,
                    "instructions": suggestion.get("instructions"),
                    "disease": suggestion.get("disease"),
                },
            )
            risk_flag = risk_flag or bool(safety.get("review_required"))
        risk_flag = risk_flag or bool(knowledge.get("warnings"))
        cards.append({"suggestion": suggestion, "drug_knowledge": knowledge, "medication_safety": safety})

    reply = _chat_image_reply(prescription, cards, current_user.language)
    prompt_text = payload.message or "Rasm yuklandi"
    save_chat_message(db, current_user.id, "user", f"__image_upload__ {prompt_text}".strip())
    save_chat_message(db, current_user.id, "assistant", reply)
    return {
        "data": {
            "reply": reply,
            "risk_flag": risk_flag,
            "suggested_actions": ["Formaga qo'llash", "Shifokorga ko'rsatish", "Dori jadvalini tekshirish"],
            "prescription": prescription,
            "medication_cards": cards,
        }
    }


@router.get("/chat/history")
def chat_history(db: DbSession, limit: int = 50, current_user=Depends(require_role("patient"))):
    """Return recent chat history for the authenticated patient."""
    history = get_chat_history(db, current_user.id, limit)
    return {
        "data": [
            {"role": item.role, "content": item.content, "timestamp": utc_iso(item.timestamp)}
            for item in history
        ]
    }


@router.post("/check-in")
def daily_check_in(payload: CheckInRequest, db: DbSession, current_user=Depends(require_role("patient"))):
    """Store a mood check-in and return a short AI response."""
    return {"data": process_check_in(db, current_user, payload.mood, payload.feelings)}


@router.post("/voice-chat")
def voice_chat(payload: VoiceChatRequest, db: DbSession, current_user=Depends(require_role("patient"))):
    """Transcribe a voice message and run it through the same AI chat support pipeline."""
    ai_chat_limiter.check(current_user.id)
    audio_bytes = _decode_audio_payload(payload.audio_base64)
    voice = get_voice_service()
    transcript = voice.transcribe(audio_bytes, mime_type=payload.mime_type, language=current_user.language)
    result = process_patient_chat(db, current_user, transcript)
    voice_reply = voice.synthesize(result["reply"], language=current_user.language)
    return {
        "data": {
            "transcript": transcript,
            "reply": result["reply"],
            "voice_base64": base64.b64encode(voice_reply[0]).decode() if voice_reply else None,
            "voice_mime_type": voice_reply[1] if voice_reply else None,
        }
    }


@router.get("/mdr-cost-calculator")
def mdr_cost_calculator(db: DbSession, current_user=Depends(require_role("patient"))):
    """Return a behavioral economics MDR-TB risk/cost explanation for the current patient."""
    return {"data": build_mdr_cost_calculator(db, current_user)}


@router.get("/medication-intelligence")
def medication_intelligence(
    db: DbSession,
    deep: bool = False,
    persist_safety: bool = False,
    current_user=Depends(require_role("patient")),
):
    """Analyze the patient's medication schedule, interaction review flags, and adherence patterns."""
    intelligence = analyze_medication_intelligence(db, current_user, use_ai=deep)
    if persist_safety:
        intelligence["stored_safety_signals"] = persist_signals_from_intelligence(db, current_user, intelligence)
    return {"data": intelligence}


@router.post("/medication-safety-check")
def medication_safety_check(
    payload: MedicationSafetyCheckRequest,
    db: DbSession,
    current_user=Depends(require_role("patient")),
):
    """Review a new medication against the current regimen before saving it."""
    return {"data": analyze_candidate_medication(db, current_user, payload.model_dump())}


@router.get("/drug-knowledge")
def drug_knowledge(
    name: str,
    dosage: str | None = None,
    doses_per_day: int | None = None,
    current_user=Depends(require_role("patient")),
):
    """Resolve a medication name via RxNorm/RxNav and return a patient-safe knowledge card."""
    if not name.strip():
        raise _http_error(status.HTTP_400_BAD_REQUEST, "MISSING_MEDICATION_NAME", "Dori nomi kerak")
    return {"data": get_drug_knowledge(name, dosage, language=current_user.language, doses_per_day=doses_per_day)}


@router.get("/drug-search")
def drug_search(
    query: str | None = None,
    q: str | None = None,
    limit: int = 8,
    current_user=Depends(require_role("patient")),
):
    """Search medication names from RxNav/local aliases before adding a drug."""
    cleaned = (query or q or "").strip()
    if len(cleaned) < 2:
        raise _http_error(status.HTTP_400_BAD_REQUEST, "QUERY_TOO_SHORT", "Kamida 2 ta belgi kiriting")
    return {"data": search_drugs(cleaned, limit=max(1, min(limit, 12)))}


@router.post("/explain-medication/{med_id}")
def explain_medication(med_id: int, db: DbSession, current_user=Depends(require_role("patient"))):
    """Explain a medication in the patient's preferred language."""
    medication = db.scalar(
        select(Medication).where(
            Medication.id == med_id,
            Medication.patient_id == current_user.id,
            Medication.is_active.is_(True),
        )
    )
    if medication is None:
        raise _http_error(status.HTTP_404_NOT_FOUND, "MEDICATION_NOT_FOUND", "Dori topilmadi")
    llm = get_llm_service()
    explanation = llm.explain_medication(medication.name, medication.disease, current_user.language)
    return {"data": {"explanation": explanation}}


@router.post("/verify-medication-photo")
def verify_medication_photo(
    payload: MedicationPhotoVerificationRequest,
    db: DbSession,
    current_user=Depends(require_role("patient")),
):
    """Verify a patient medication photo using Gemini Vision when available."""
    ai_chat_limiter.check(current_user.id)
    medication = None
    if payload.medication_id is not None:
        medication = db.scalar(
            select(Medication).where(
                Medication.id == payload.medication_id,
                Medication.patient_id == current_user.id,
                Medication.is_active.is_(True),
            )
        )
        if medication is None:
            raise _http_error(status.HTTP_404_NOT_FOUND, "MEDICATION_NOT_FOUND", "Dori topilmadi")

    image_bytes = _decode_image_payload(payload.image_base64)
    llm = get_llm_service()
    result = llm.verify_medication_photo(
        image_bytes=image_bytes,
        mime_type=payload.mime_type,
        medication_name=medication.name if medication else None,
        dosage=medication.dosage if medication else None,
        language=current_user.language,
    )
    return {"data": result}


@router.post("/read-prescription")
def read_prescription(payload: ImageAnalysisRequest, current_user=Depends(require_role("patient"))):
    """Read a prescription/photo and return medication suggestions."""
    ai_chat_limiter.check(current_user.id)
    image_bytes = _decode_image_payload(payload.image_base64)
    llm = get_llm_service()
    return {
        "data": llm.read_prescription_image(
            image_bytes=image_bytes,
            mime_type=payload.mime_type,
            language=current_user.language,
        )
    }


@router.get("/my-safety-signals")
def patient_safety_signals(
    db: DbSession,
    current_user=Depends(require_role("patient")),
):
    """Return the patient's own safety signals with doctor review status.

    Only signals that have been reviewed by a doctor are shown with full action details.
    Active/pending signals show status but not doctor's modified action (gating).
    """
    signals = list(
        db.scalars(
            select(SafetySignal)
            .where(SafetySignal.patient_id == current_user.id)
            .order_by(SafetySignal.updated_at.desc())
            .limit(50)
        ).all()
    )
    data = []
    for signal in signals:
        reviewed = signal.status in ("reviewed", "dismissed")
        entry = {
            "id": signal.id,
            "severity": signal.severity,
            "title": signal.title,
            "message": signal.message,
            "status": signal.status,
            "doctor_review_status": signal.doctor_review_status,
            "created_at": utc_iso(signal.created_at),
            "updated_at": utc_iso(signal.updated_at),
        }
        # Only show doctor's action/recommendation after review (gating)
        if reviewed:
            review = db.scalar(
                select(DoctorReview)
                .where(DoctorReview.signal_id == signal.id)
                .order_by(DoctorReview.created_at.desc())
                .limit(1)
            )
            if review:
                entry["doctor_action"] = review.action
                entry["doctor_note"] = review.note
                entry["doctor_recommendation"] = review.modified_action
        else:
            entry["doctor_action"] = None
            entry["doctor_note"] = None
            entry["doctor_recommendation"] = None
        data.append(entry)
    return {"data": data}


@router.post("/feedback")
def ai_feedback(payload: AIFeedbackRequest, db: DbSession, current_user=Depends(require_role("patient"))):
    """Submit thumbs-up/down feedback on an AI response for continuous improvement."""
    feedback = AIFeedback(
        user_id=current_user.id,
        message_content=payload.message_content[:2000],
        rating=payload.rating,
        comment=payload.comment,
    )
    db.add(feedback)
    db.commit()
    return {"data": {"id": feedback.id, "status": "received"}}
