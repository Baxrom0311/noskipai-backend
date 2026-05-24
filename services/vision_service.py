from __future__ import annotations

from functools import lru_cache

from services.llm_service import GeminiService, get_llm_service


class VisionService:
    def __init__(self, llm: GeminiService):
        self.llm = llm

    def confirm_dot(
        self,
        *,
        frames: list[dict],
        medication_name: str | None,
        dosage: str | None,
        language: str,
    ) -> dict:
        return self.llm.verify_visual_dot_frames(
            frames=frames,
            medication_name=medication_name,
            dosage=dosage,
            language=language,
        )

    def count_pills(
        self,
        *,
        image_bytes: bytes,
        mime_type: str,
        medication_name: str | None,
        dosage: str | None,
        language: str,
    ) -> dict:
        return self.llm.count_pills_in_bottle(
            image_bytes=image_bytes,
            mime_type=mime_type,
            medication_name=medication_name,
            dosage=dosage,
            language=language,
        )


@lru_cache
def get_vision_service() -> VisionService:
    return VisionService(get_llm_service())
