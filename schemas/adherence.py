from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class AdherenceLogCreate(BaseModel):
    medication_id: int = Field(gt=0)
    scheduled_time: datetime
    taken_at: datetime
    mood: Literal["good", "tired", "sick"] | None = None
    side_effects: str | None = None
    notes: str | None = None


class AdherenceMissedCreate(BaseModel):
    medication_id: int = Field(gt=0)
    scheduled_time: datetime
    notes: str | None = None

