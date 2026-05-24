from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, model_validator


class ReviewAction(str, Enum):
    confirm = "confirm"
    dismiss = "dismiss"
    modify = "modify"
    request_info = "request_info"


class DoctorReviewCreate(BaseModel):
    action: ReviewAction
    note: str | None = None
    modified_action: str | None = Field(None, description="Doctor's alternative recommendation when action=modify")

    @model_validator(mode="after")
    def validate_modify_requires_action(self):
        if self.action == ReviewAction.modify and not self.modified_action:
            raise ValueError("modified_action majburiy when action=modify")
        return self


class DoctorReviewResponse(BaseModel):
    id: int
    signal_id: int
    doctor_id: int
    action: str
    note: str | None
    modified_action: str | None
    created_at: datetime

    model_config = {"from_attributes": True}
