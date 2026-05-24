from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from functools import lru_cache

from config import get_settings
from services.llm_service import get_llm_service


logger = logging.getLogger(__name__)


class VoiceService:
    def transcribe(self, audio_bytes: bytes, *, mime_type: str = "audio/ogg", language: str = "uz") -> str:
        if len(audio_bytes) < 1000:
            return self._fallback_transcript(language)
        llm = get_llm_service()
        if not llm.enabled or llm.model is None:
            return self._fallback_transcript(language)
        prompt = (
            "Return JSON only. Transcribe this patient voice message.\n"
            "If the audio is invalid, silent, too short, or unintelligible, set transcript to null and confidence to 0. "
            "Do not invent words that are not clearly audible.\n"
            f"Expected language: {language}.\n"
            'Schema: {"transcript": str|null, "confidence": 0-100}'
        )
        try:
            response = llm.model.generate_content([prompt, {"mime_type": mime_type, "data": audio_bytes}])
            data = _load_json_object(response.text or "")
            transcript = data.get("transcript")
            confidence = int(data.get("confidence") or 0)
            if not transcript or confidence < 30:
                return self._fallback_transcript(language)
            return str(transcript).strip()[:2000] or self._fallback_transcript(language)
        except Exception as exc:
            logger.warning("Voice transcription failed: %s", exc)
            return self._fallback_transcript(language)

    def synthesize(self, text: str, *, language: str = "uz") -> tuple[bytes, str] | None:
        settings = get_settings()
        if not settings.elevenlabs_api_key:
            return None
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{settings.elevenlabs_voice_id}?output_format=opus_48000_64"
        payload = json.dumps(
            {
                "text": text[:2500],
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {"stability": 0.45, "similarity_boost": 0.75},
            }
        ).encode()
        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "audio/ogg",
                "xi-api-key": settings.elevenlabs_api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.read(), "audio/ogg"
        except (urllib.error.URLError, TimeoutError) as exc:
            logger.warning("Voice synthesis failed: %s", exc)
            return None

    def _fallback_transcript(self, language: str) -> str:
        if language == "ru":
            return "Мне нужна помощь с лекарствами."
        if language == "en":
            return "I need help with my medicine."
        return "Dorilarim bo'yicha yordam kerak."


@lru_cache
def get_voice_service() -> VoiceService:
    return VoiceService()


def _load_json_object(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        parts = cleaned.split("```")
        cleaned = parts[1] if len(parts) > 1 else cleaned
        cleaned = cleaned.replace("json", "", 1).strip()
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        cleaned = match.group(0)
    loaded = json.loads(cleaned)
    return loaded if isinstance(loaded, dict) else {}
