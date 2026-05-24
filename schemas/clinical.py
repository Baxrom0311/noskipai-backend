from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class SafetySignalResponse(BaseModel):
    id: int | None = None
    patient_id: int
    rule_code: str
    source: str
    severity: str
    title: str
    message: str
    action: str
    related_data: dict
    status: str = "active"
    created_at: datetime | None = None


class ClinicalEvaluationResponse(BaseModel):
    generated_at: datetime
    patient_id: int
    live_signals: list[SafetySignalResponse]
    stored_signals: list[SafetySignalResponse]
    summary: str
