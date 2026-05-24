from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from schemas.user import PHONE_REGEX


class FamilyConnectCreate(BaseModel):
    phone: str
    relationship: str = Field(min_length=1, max_length=50)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        if not PHONE_REGEX.match(value):
            raise ValueError("Phone must match +998XXXXXXXXX")
        return value

