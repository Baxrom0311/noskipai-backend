from __future__ import annotations

import re
from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


TIME_REGEX = re.compile(r"^\d{2}:\d{2}$")


class MedicationBase(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    dosage: str = Field(min_length=1, max_length=255)
    frequency: str = Field(min_length=1, max_length=255)
    times: list[str]
    start_date: date
    end_date: date | None = None
    instructions: str | None = None
    disease: str | None = Field(default=None, max_length=255)

    @field_validator("times")
    @classmethod
    def validate_times(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("At least one time is required")
        for item in value:
            if not TIME_REGEX.match(item):
                raise ValueError("Times must match HH:MM")
            hours, minutes = map(int, item.split(":"))
            if hours > 23 or minutes > 59:
                raise ValueError("Times must match HH:MM")
        return value

    @model_validator(mode="after")
    def validate_dates(self):
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date must be greater than or equal to start_date")
        return self


class MedicationCreate(MedicationBase):
    pass


class MedicationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    dosage: str | None = Field(default=None, min_length=1, max_length=255)
    frequency: str | None = Field(default=None, min_length=1, max_length=255)
    times: list[str] | None = None
    start_date: date | None = None
    end_date: date | None = None
    instructions: str | None = None
    disease: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None

    @field_validator("times")
    @classmethod
    def validate_times(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        if not value:
            raise ValueError("At least one time is required")
        for item in value:
            if not TIME_REGEX.match(item):
                raise ValueError("Times must match HH:MM")
            hours, minutes = map(int, item.split(":"))
            if hours > 23 or minutes > 59:
                raise ValueError("Times must match HH:MM")
        return value

    @model_validator(mode="after")
    def validate_dates(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must be greater than or equal to start_date")
        return self


class MedicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    patient_id: int
    name: str
    dosage: str
    frequency: str
    times: list[str]
    start_date: date
    end_date: date | None
    instructions: str | None
    disease: str | None
    rxcui: str | None = None
    rxnorm_name: str | None = None
    active_ingredients: list[dict] = Field(default_factory=list)
    drug_source: str | None = None
    drug_knowledge_snapshot: dict | None = None
    knowledge_checked_at: str | None = None
    is_active: bool
