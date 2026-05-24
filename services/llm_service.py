from __future__ import annotations

import json
import logging
import re
from functools import lru_cache

from config import get_settings
from services.prompt_templates import RISK_ANALYSIS_PROMPT

try:
    import google.generativeai as genai
except ImportError:  # pragma: no cover - optional dependency at runtime
    genai = None


logger = logging.getLogger(__name__)


NEGATIVE_KEYWORDS_UZ = [
    "to'xtat",
    "ichmayman",
    "ichmoqchi emas",
    "kerak emas",
    "charchadim",
    "yon ta'sir",
    "yomon",
    "foydasi yo'q",
    "pul",
    "qimmat",
    "uyat",
    "yashirmoq",
    "unutdim",
    "qaysi dori",
]
NEGATIVE_KEYWORDS_RU = [
    "хочу бросить",
    "не хочу",
    "устал",
    "побочка",
    "плохо",
    "не помогает",
    "дорого",
    "стыд",
    "забыл",
    "запутался",
]
NEGATIVE_KEYWORDS_EN = [
    "want to stop",
    "do not want",
    "tired",
    "side effect",
    "feels bad",
    "not helping",
    "expensive",
    "ashamed",
    "forgot",
    "confused",
]

CRISIS_KEYWORDS = [
    "o'zimni o'ldirish",
    "yashashni xohlamayman",
    "umidsiz",
    "не хочу жить",
    "покончить с собой",
    "suicide",
    "kill myself",
]

SIDE_EFFECT_HINTS = {
    "uz": ["bosh og'ri", "ko'ngil", "qus", "toshma", "isitma", "og'riq", "ayni"],
    "ru": ["голов", "тошн", "сып", "температ", "рвот", "боль"],
    "en": ["headache", "nausea", "rash", "vomit", "pain", "fever", "dizzy"],
}


def detect_language(message: str, default_language: str = "uz") -> str:
    lowered = message.lower()
    cyrillic_count = sum(1 for char in lowered if "а" <= char <= "я" or char == "ё")
    if cyrillic_count > max(3, len(lowered) * 0.2):
        return "ru"
    if re.search(r"\b(the|and|pain|doctor|medicine|stop|feel)\b", lowered):
        return "en"
    return default_language


def detect_crisis(message: str) -> bool:
    lowered = message.lower()
    return any(keyword in lowered for keyword in CRISIS_KEYWORDS)


def detect_negative_intent(message: str) -> bool:
    lowered = message.lower()
    return any(
        keyword in lowered
        for keyword in NEGATIVE_KEYWORDS_UZ + NEGATIVE_KEYWORDS_RU + NEGATIVE_KEYWORDS_EN
    )


class GeminiService:
    def __init__(self, api_key: str | None, model_name: str):
        self.api_key = api_key
        self.model_name = model_name
        self.enabled = bool(api_key and genai is not None)
        self.model = None
        self.json_model = None
        if self.enabled:
            try:
                genai.configure(api_key=api_key)
                self.model = genai.GenerativeModel(
                    model_name=model_name,
                    generation_config={"temperature": 0.7, "max_output_tokens": 500, "top_p": 0.9},
                )
                # Dedicated model for structured JSON output — forces Gemini to
                # return valid JSON, avoiding truncated-string parse errors.
                self.json_model = genai.GenerativeModel(
                    model_name=model_name,
                    generation_config={
                        "temperature": 0.3,
                        "max_output_tokens": 1024,
                        "top_p": 0.8,
                        "response_mime_type": "application/json",
                    },
                )
            except Exception as exc:
                logger.warning("Failed to initialize Gemini model %s: %s", model_name, exc)
                self.enabled = False
                self.model = None
                self.json_model = None

    def chat(self, system_prompt: str, user_message: str, history: list[dict] | None = None, language: str = "uz") -> str:
        if not self.enabled or self.model is None:
            return self._fallback_chat(user_message, language)

        conversation = [{"role": "user", "parts": [system_prompt]}]
        if history:
            for item in history[-6:]:
                role = "user" if item["role"] == "user" else "model"
                conversation.append({"role": role, "parts": [item["content"]]})
        try:
            chat = self.model.start_chat(history=conversation)
            response = chat.send_message(user_message)
            return response.text.strip()
        except Exception as exc:
            logger.warning("Gemini chat call failed for %s: %s", self.model_name, exc)
            return self._fallback_chat(user_message, language)

    def detect_side_effects(self, message: str, language: str = "uz") -> dict:
        if not self.enabled or self.model is None:
            return self._fallback_side_effects(message, language)

        prompt = (
            "Return JSON only. Determine whether this patient message describes a side effect.\n"
            f"Message: {message}\n"
            'Schema: {"is_side_effect": bool, "severity": "mild|moderate|severe", "symptoms": [str], "needs_doctor": bool}'
        )
        try:
            response = self.model.generate_content(prompt)
            text = response.text.strip()
            if text.startswith("```"):
                text = text.split("```")[1].replace("json", "").strip()
            return json.loads(text)
        except Exception as exc:
            logger.warning("Gemini side-effect detection failed for %s: %s", self.model_name, exc)
            return self._fallback_side_effects(message, language)

    def analyze_risk(self, factors: list[dict], score: int, level: str, language: str = "uz") -> str:
        if not self.enabled or self.model is None:
            return self._fallback_risk_analysis(factors, score, level, language)

        language_name = {"uz": "Uzbek", "ru": "Russian", "en": "English"}.get(language, "Uzbek")
        factors_text = "\n".join(f"- {factor['name']}: {factor['description']} (+{factor['weight']})" for factor in factors)
        prompt = RISK_ANALYSIS_PROMPT.format(
            factors_text=factors_text or "- No major factors",
            score=score,
            level=level,
            language_name=language_name,
        )
        try:
            response = self.model.generate_content(prompt)
            text = response.text.strip()
            if _looks_truncated(text):
                return self._fallback_risk_analysis(factors, score, level, language)
            return text
        except Exception as exc:
            logger.warning("Gemini risk analysis failed for %s: %s", self.model_name, exc)
            return self._fallback_risk_analysis(factors, score, level, language)

    def explain_medication(self, med_name: str, disease: str | None, language: str = "uz") -> str:
        if not self.enabled or self.model is None:
            return self._fallback_medication_explanation(med_name, disease, language)

        prompt = (
            f"Explain {med_name} for a patient with {disease or 'a chronic condition'} in {language}. "
            "Keep it brief. Cover what it does, why adherence matters, common side effects calmly, and when to call a doctor. "
            "Do not change dosage or diagnose."
        )
        try:
            response = self.model.generate_content(prompt)
            return response.text.strip()
        except Exception as exc:
            logger.warning("Gemini medication explanation failed for %s: %s", self.model_name, exc)
            return self._fallback_medication_explanation(med_name, disease, language)

    def _fallback_chat(self, user_message: str, language: str) -> str:
        if language == "ru":
            if detect_negative_intent(user_message):
                return "Я понимаю, что вам сейчас тяжело. Пожалуйста, не меняйте лечение самостоятельно и обсудите это с врачом при первой возможности."
            return "Спасибо, что написали. Я рядом, чтобы поддержать вас, и если состояние ухудшается или есть побочные эффекты, лучше связаться с врачом."
        if language == "en":
            if detect_negative_intent(user_message):
                return "I hear that this feels difficult right now. Please avoid changing treatment on your own and talk to your doctor as soon as you can."
            return "Thank you for sharing this. I am here to support you, and if symptoms are getting worse or you suspect side effects, please contact your doctor."
        if detect_negative_intent(user_message):
            return "Sizni tushunaman, hozir bu jarayon og'ir tuyulishi mumkin. Davolanishni o'zingizcha o'zgartirmang va imkon qadar tezroq shifokoringiz bilan gaplashing."
        return "Yozganingiz uchun rahmat. Men sizni qo'llab-quvvatlash uchun shu yerdaman, agar ahvolingiz yomonlashsa yoki yon ta'sir sezsangiz, shifokorga murojaat qiling."

    def _fallback_side_effects(self, message: str, language: str) -> dict:
        lowered = message.lower()
        hints = SIDE_EFFECT_HINTS.get(language, SIDE_EFFECT_HINTS["uz"])
        matches = [hint for hint in hints if hint in lowered]
        is_side_effect = bool(matches)
        severity = "moderate" if is_side_effect else "mild"
        needs_doctor = len(matches) >= 2 or "toshma" in lowered or "rash" in lowered or "сып" in lowered
        return {
            "is_side_effect": is_side_effect,
            "severity": severity if is_side_effect else None,
            "symptoms": matches[:3],
            "needs_doctor": needs_doctor,
        }

    def _fallback_risk_analysis(self, factors: list[dict], score: int, level: str, language: str) -> str:
        main_factor = factors[0]["description"] if factors else "Yirik xavf omili aniqlanmadi"
        if language == "ru":
            return f"Текущий риск оценивается как {level} ({score}/100). Основной сигнал: {main_factor}. Нужны более частая связь с пациентом и контроль врача."
        if language == "en":
            return f"The current risk is {level} ({score}/100). The main signal is: {main_factor}. Closer follow-up from a caregiver or doctor is recommended."
        return f"Joriy risk darajasi {level} ({score}/100). Asosiy signal: {main_factor}. Bemor bilan yaqinroq aloqa va shifokor nazorati tavsiya etiladi."

    def _fallback_medication_explanation(self, med_name: str, disease: str | None, language: str) -> str:
        disease_text = disease or "sizning holatingiz"
        if language == "ru":
            return f"{med_name} обычно назначают для контроля {disease_text}. Его важно принимать регулярно, а при выраженных побочных эффектах лучше сразу связаться с врачом."
        if language == "en":
            return f"{med_name} is commonly used to help control {disease_text}. Taking it consistently matters, and if stronger side effects appear, you should contact your doctor."
        return f"{med_name} odatda {disease_text}ni nazorat qilishga yordam beradi. Uni muntazam ichish muhim, kuchli yon ta'sir bo'lsa esa shifokorga murojaat qiling."

    def verify_medication_photo(
        self,
        *,
        image_bytes: bytes,
        mime_type: str,
        medication_name: str | None,
        dosage: str | None,
        language: str = "uz",
    ) -> dict:
        if not self.enabled or self.model is None:
            return self._fallback_photo_verification(medication_name, dosage, language)

        prompt = (
            "Return JSON only. You are checking whether a patient photo likely contains the medication they are about to take.\n"
            "Do not identify people. Focus only on visible pills, blister packs, boxes, labels, color, shape, count, and readable text.\n"
            f"Expected medication: {medication_name or 'unknown'}\n"
            f"Expected dosage: {dosage or 'unknown'}\n"
            f"Patient language: {language}\n"
            'Schema: {"pill_visible": bool, "medication_match": "yes|possible|no|unknown", "confidence": 0-100, '
            '"detected_text": [str], "observations": [str], "patient_message": str, "warnings": [str]}'
        )
        try:
            response = self.model.generate_content([prompt, {"mime_type": mime_type, "data": image_bytes}])
            data = _load_json_object(response.text)
            return {
                "pill_visible": bool(data.get("pill_visible")),
                "medication_match": str(data.get("medication_match", "unknown")),
                "confidence": _clamp_int(data.get("confidence"), 0, 100),
                "detected_text": _string_list(data.get("detected_text")),
                "observations": _string_list(data.get("observations")),
                "patient_message": str(data.get("patient_message") or self._photo_success_message(language)),
                "warnings": _string_list(data.get("warnings")),
            }
        except Exception as exc:
            logger.warning("Gemini medication photo verification failed for %s: %s", self.model_name, exc)
            return self._fallback_photo_verification(medication_name, dosage, language)

    def count_pills_in_bottle(
        self,
        *,
        image_bytes: bytes,
        mime_type: str,
        medication_name: str | None,
        dosage: str | None,
        language: str = "uz",
    ) -> dict:
        if not self.enabled or self.model is None:
            return self._fallback_pill_count(medication_name, dosage, language)

        prompt = (
            "Return JSON only. Count visible pills/tablets/capsules in this photo of a medication bottle, blister, or opened package.\n"
            "If pills are occluded or not countable, set visible_count to null and confidence low. Do not identify people.\n"
            f"Expected medication: {medication_name or 'unknown'}\n"
            f"Expected dosage: {dosage or 'unknown'}\n"
            f"Patient language: {language}\n"
            'Schema: {"container_visible": bool, "visible_count": int|null, "count_confidence": 0-100, '
            '"medication_match": "yes|possible|no|unknown", "readable_text": [str], '
            '"observations": [str], "warnings": [str], "patient_message": str}'
        )
        try:
            response = self.model.generate_content([prompt, {"mime_type": mime_type, "data": image_bytes}])
            data = _load_json_object(response.text)
            visible_count = _nullable_int(data.get("visible_count"), 0, 2000)
            return {
                "container_visible": bool(data.get("container_visible")),
                "visible_count": visible_count,
                "count_confidence": _clamp_int(data.get("count_confidence"), 0, 100),
                "medication_match": str(data.get("medication_match", "unknown")),
                "readable_text": _string_list(data.get("readable_text")),
                "observations": _string_list(data.get("observations")),
                "warnings": _string_list(data.get("warnings")),
                "patient_message": str(data.get("patient_message") or self._pill_count_message(language, visible_count)),
            }
        except Exception as exc:
            logger.warning("Gemini pill bottle audit failed for %s: %s", self.model_name, exc)
            return self._fallback_pill_count(medication_name, dosage, language)

    def read_prescription_image(self, *, image_bytes: bytes, mime_type: str, language: str = "uz") -> dict:
        if not self.enabled or self.model is None:
            return self._fallback_prescription_read(language)

        prompt = (
            "Return JSON only. Extract medication schedule information from this prescription/photo.\n"
            "This is for patient data entry assistance, not medical advice. If unclear, set confidence low and keep fields null.\n"
            f"Patient language: {language}\n"
            'Schema: {"medications": [{"name": str|null, "dosage": str|null, "frequency": str|null, '
            '"times": [\"HH:MM\"], "instructions": str|null, "disease": str|null, "confidence": 0-100}], '
            '"summary": str, "warnings": [str]}'
        )
        try:
            response = self.model.generate_content([prompt, {"mime_type": mime_type, "data": image_bytes}])
            data = _load_json_object(response.text)
            medications = []
            for item in data.get("medications") or []:
                if not isinstance(item, dict):
                    continue
                medications.append(
                    {
                        "name": _nullable_string(item.get("name")),
                        "dosage": _nullable_string(item.get("dosage")),
                        "frequency": _nullable_string(item.get("frequency")),
                        "times": _time_list(item.get("times")),
                        "instructions": _nullable_string(item.get("instructions")),
                        "disease": _nullable_string(item.get("disease")),
                        "confidence": _clamp_int(item.get("confidence"), 0, 100),
                    }
                )
            return {
                "medications": medications[:8],
                "summary": str(data.get("summary") or self._prescription_summary(language, len(medications))),
                "warnings": _string_list(data.get("warnings")),
            }
        except Exception as exc:
            logger.warning("Gemini prescription vision failed for %s: %s", self.model_name, exc)
            return self._fallback_prescription_read(language)

    def verify_visual_dot_frames(
        self,
        *,
        frames: list[dict],
        medication_name: str | None,
        dosage: str | None,
        language: str = "uz",
    ) -> dict:
        vision_model = self.json_model or self.model
        if not self.enabled or vision_model is None:
            return self._fallback_visual_dot(medication_name, dosage, language)

        prompt = (
            "You are checking a short medication adherence video represented by ordered frames.\n"
            "Do not identify the person. Do not infer sensitive identity. Only evaluate whether the frames likely show a patient preparing and taking medication.\n"
            f"Expected medication: {medication_name or 'unknown'}\n"
            f"Expected dosage: {dosage or 'unknown'}\n"
            f"Patient language: {language}\n"
            'Return a JSON object with these exact keys: '
            '"face_visible" (bool), "pill_visible" (bool), "mouth_or_swallow_visible" (bool), '
            '"ingestion_likely" (bool), "medication_match" (one of: "yes", "possible", "no", "unknown"), '
            '"confidence" (integer 0-100), "observations" (array of short strings), '
            '"patient_message" (string in the patient\'s language), "warnings" (array of strings).'
        )
        parts: list[object] = [prompt]
        for frame in frames[:5]:
            parts.append({"mime_type": frame["mime_type"], "data": frame["image_bytes"]})
        try:
            response = vision_model.generate_content(parts)
            data = _load_json_object(response.text)
            return {
                "face_visible": bool(data.get("face_visible")),
                "pill_visible": bool(data.get("pill_visible")),
                "mouth_or_swallow_visible": bool(data.get("mouth_or_swallow_visible")),
                "ingestion_likely": bool(data.get("ingestion_likely")),
                "medication_match": str(data.get("medication_match", "unknown")),
                "confidence": _clamp_int(data.get("confidence"), 0, 100),
                "observations": _string_list(data.get("observations")),
                "patient_message": str(data.get("patient_message") or self._visual_dot_message(language, False)),
                "warnings": _string_list(data.get("warnings")),
            }
        except Exception as exc:
            logger.warning("Gemini visual DOT verification failed for %s: %s", self.model_name, exc)
            return self._fallback_visual_dot(medication_name, dosage, language)

    def _fallback_photo_verification(self, medication_name: str | None, dosage: str | None, language: str) -> dict:
        expected = " ".join(item for item in [medication_name, dosage] if item)
        if language == "ru":
            message = "Фото принято. Gemini Vision сейчас недоступен, поэтому проверьте название лекарства вручную."
        elif language == "en":
            message = "Photo received. Gemini Vision is unavailable right now, so please check the medication name manually."
        else:
            message = "Rasm qabul qilindi. Gemini Vision hozir ishlamadi, dorining nomini qo'lda tekshirib oling."
        return {
            "pill_visible": False,
            "medication_match": "unknown",
            "confidence": 0,
            "detected_text": [],
            "observations": [f"Kutilgan dori: {expected or 'nomaʼlum'}"],
            "patient_message": message,
            "warnings": ["AI tekshiruv fallback rejimida ishladi"],
        }

    def _fallback_pill_count(self, medication_name: str | None, dosage: str | None, language: str) -> dict:
        expected = " ".join(item for item in [medication_name, dosage] if item)
        return {
            "container_visible": False,
            "visible_count": None,
            "count_confidence": 0,
            "medication_match": "unknown",
            "readable_text": [],
            "observations": [f"Kutilgan dori: {expected or 'nomaʼlum'}"],
            "warnings": ["Pill bottle audit fallback rejimida ishladi"],
            "patient_message": self._pill_count_message(language, None),
        }

    def _fallback_prescription_read(self, language: str) -> dict:
        if language == "ru":
            summary = "Gemini Vision недоступен. Введите название, дозировку и время приёма вручную."
        elif language == "en":
            summary = "Gemini Vision is unavailable. Please enter name, dosage, and schedule manually."
        else:
            summary = "Gemini Vision hozir ishlamadi. Dori nomi, dozasi va vaqtlarini qo'lda kiriting."
        return {"medications": [], "summary": summary, "warnings": ["AI o'qish fallback rejimida ishladi"]}

    def _fallback_visual_dot(self, medication_name: str | None, dosage: str | None, language: str) -> dict:
        expected = " ".join(item for item in [medication_name, dosage] if item)
        return {
            "face_visible": False,
            "pill_visible": False,
            "mouth_or_swallow_visible": False,
            "ingestion_likely": False,
            "medication_match": "unknown",
            "confidence": 0,
            "observations": [f"Kutilgan dori: {expected or 'nomaʼlum'}"],
            "patient_message": self._visual_dot_message(language, True),
            "warnings": ["Visual DOT fallback rejimida ishladi"],
        }

    def _photo_success_message(self, language: str) -> str:
        if language == "ru":
            return "Фото проверено. Если лекарство выглядит не так, как обычно, уточните у врача."
        if language == "en":
            return "Photo checked. If the medicine looks different than usual, confirm with your doctor."
        return "Rasm tekshirildi. Dori odatdagidan boshqacha ko'rinsa, shifokor bilan aniqlashtiring."

    def _pill_count_message(self, language: str, visible_count: int | None) -> str:
        if language == "ru":
            return "Количество таблеток оценено." if visible_count is not None else "Фото принято, но таблетки посчитать не удалось."
        if language == "en":
            return "Pill count estimated." if visible_count is not None else "Photo received, but pills could not be counted."
        return f"Taxminiy tablet soni: {visible_count}." if visible_count is not None else "Rasm qabul qilindi, lekin tabletlar sonini sanab bo'lmadi."

    def _prescription_summary(self, language: str, count: int) -> str:
        if language == "ru":
            return f"Найдено лекарств: {count}. Проверьте данные перед сохранением."
        if language == "en":
            return f"Found {count} medication(s). Review before saving."
        return f"{count} ta dori topildi. Saqlashdan oldin tekshirib chiqing."

    def _visual_dot_message(self, language: str, fallback: bool) -> str:
        if language == "ru":
            return "Видео принято, но AI-проверка сейчас недоступна." if fallback else "Видео DOT проверено."
        if language == "en":
            return "Video received, but AI verification is unavailable right now." if fallback else "Video DOT checked."
        return "Video qabul qilindi, lekin AI tekshiruv hozir ishlamadi." if fallback else "Video DOT tekshirildi."


def _load_json_object(text: str) -> dict:
    """Robustly extract a JSON object from Gemini output.

    Handles markdown code fences, truncated strings, and other common
    Gemini response quirks that cause json.loads to fail.
    """
    cleaned = text.strip()
    # Strip markdown code fences
    if cleaned.startswith("```"):
        parts = cleaned.split("```")
        cleaned = parts[1] if len(parts) > 1 else cleaned
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
        cleaned = cleaned.strip()
    # Isolate the JSON object
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end >= start:
        cleaned = cleaned[start : end + 1]
    # First attempt: parse as-is
    try:
        loaded = json.loads(cleaned)
        return loaded if isinstance(loaded, dict) else {}
    except json.JSONDecodeError:
        pass
    # Second attempt: fix common issues — unterminated strings, trailing commas
    repaired = cleaned
    # Remove trailing commas before } or ]
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    # Try to close unterminated strings by adding a quote before known delimiters
    repaired = re.sub(r'"([^"]*?)\n', r'"\1"\n', repaired)
    try:
        loaded = json.loads(repaired)
        return loaded if isinstance(loaded, dict) else {}
    except json.JSONDecodeError:
        pass
    # Third attempt: regex extraction of key-value pairs
    result: dict = {}
    for match in re.finditer(r'"(\w+)"\s*:\s*("[^"]*"|\d+|true|false|null|\[[^\]]*\])', cleaned, re.IGNORECASE):
        key = match.group(1)
        raw_val = match.group(2)
        try:
            result[key] = json.loads(raw_val)
        except json.JSONDecodeError:
            result[key] = raw_val.strip('"')
    if result:
        return result
    raise ValueError(f"Cannot parse JSON from Gemini output: {text[:200]}")


def _clamp_int(value, minimum: int, maximum: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        number = minimum
    return max(minimum, min(maximum, number))


def _nullable_int(value, minimum: int, maximum: int) -> int | None:
    if value is None:
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return max(minimum, min(maximum, number))


def _looks_truncated(text: str) -> bool:
    if len(text) < 40:
        return True
    return text[-1] not in {".", "!", "?", "。", "؟"}


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None][:10]


def _nullable_string(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _time_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    times = []
    for item in value:
        text = str(item).strip()
        if re.fullmatch(r"\d{2}:\d{2}", text):
            times.append(text)
    return times[:6]


@lru_cache
def get_llm_service() -> GeminiService:
    settings = get_settings()
    return GeminiService(settings.gemini_api_key, settings.gemini_model)
