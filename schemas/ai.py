from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


TIME_REGEX = re.compile(r"^\d{2}:\d{2}$")


# --- Evidence Cards & Structured Response ---


class EvidenceCard(BaseModel):
    source: str = Field(description="Data source: rxnorm, openfda, local_rules, clinical_profile")
    title: str
    snippet: str
    url: str | None = None
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)


class StructuredChatResponse(BaseModel):
    reply: str
    intent: str = "general"
    safety_level: Literal["safe", "caution", "warning", "critical"] = "safe"
    evidence_cards: list[EvidenceCard] = Field(default_factory=list)
    suggested_actions: list[str] = Field(default_factory=list)
    risk_flag: bool = False


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class CheckInRequest(BaseModel):
    mood: Literal["good", "tired", "sick"]
    feelings: str | None = Field(default=None, max_length=2000)


class ImageAnalysisRequest(BaseModel):
    image_base64: str = Field(min_length=20, max_length=12_000_000)
    mime_type: str = Field(default="image/jpeg", max_length=100)


class ChatImageRequest(ImageAnalysisRequest):
    message: str | None = Field(default=None, max_length=1000)


class MedicationPhotoVerificationRequest(ImageAnalysisRequest):
    medication_id: int | None = Field(default=None, gt=0)


class VisualDotFrame(ImageAnalysisRequest):
    pass


class VisualDotVerificationRequest(BaseModel):
    frames: list[VisualDotFrame] = Field(min_length=2, max_length=5)
    medication_id: int | None = Field(default=None, gt=0)
    scheduled_time: datetime | None = None


class MedicationSafetyCheckRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    dosage: str = Field(min_length=1, max_length=255)
    frequency: str | None = Field(default=None, max_length=255)
    times: list[str] = Field(min_length=1, max_length=12)
    instructions: str | None = Field(default=None, max_length=2000)
    disease: str | None = Field(default=None, max_length=255)

    @field_validator("times")
    @classmethod
    def validate_times(cls, value: list[str]) -> list[str]:
        for item in value:
            if not TIME_REGEX.match(item):
                raise ValueError("Times must match HH:MM")
            hours, minutes = map(int, item.split(":"))
            if hours > 23 or minutes > 59:
                raise ValueError("Times must match HH:MM")
        return sorted(dict.fromkeys(value))


class AIFeedbackRequest(BaseModel):
    message_content: str = Field(min_length=1, max_length=4000)
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=500)
