from __future__ import annotations

from datetime import date as date_type, datetime
from typing import Literal

from pydantic import BaseModel, Field


FamilyMoodSignal = Literal["good", "tired", "bad"]


class FamilyObservationCreate(BaseModel):
    patient_id: int = Field(gt=0)
    date: date_type | None = None
    mood_signal: FamilyMoodSignal
    took_medication: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class FamilyObservationResponse(BaseModel):
    id: int
    family_member_id: int
    patient_id: int
    date: date_type
    mood_signal: FamilyMoodSignal
    took_medication: bool
    notes: str | None
    created_at: datetime


class FamilyObservationSummary(BaseModel):
    observations: list[FamilyObservationResponse]
    mismatch: dict
