from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


PregnancyStatus = Literal["not_applicable", "not_pregnant", "pregnant", "planning", "unknown"]
AlcoholUse = Literal["none", "rare", "weekly", "daily", "unknown"]


class ClinicalProfileUpdate(BaseModel):
    conditions: list[str] | None = Field(default=None, max_length=30)
    allergies: list[str] | None = Field(default=None, max_length=30)
    kidney_disease: bool | None = None
    liver_disease: bool | None = None
    pregnancy_status: PregnancyStatus | None = None
    alcohol_use: AlcoholUse | None = None
    weight_kg: float | None = Field(default=None, ge=1, le=350)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("conditions", "allergies")
    @classmethod
    def clean_text_list(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        cleaned = []
        seen = set()
        for item in value:
            text = " ".join(str(item).strip().split())
            key = text.lower()
            if not text or key in seen:
                continue
            seen.add(key)
            cleaned.append(text[:120])
        return cleaned[:30]
