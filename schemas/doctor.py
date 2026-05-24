from __future__ import annotations

from pydantic import BaseModel, field_validator

from schemas.user import PHONE_REGEX


class DoctorConnectCreate(BaseModel):
    phone: str

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        if not PHONE_REGEX.match(value):
            raise ValueError("Phone must match +998XXXXXXXXX")
        return value
