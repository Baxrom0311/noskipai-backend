from __future__ import annotations

import re
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator


PHONE_REGEX = re.compile(r"^\+998\d{9}$")


class UserCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=255)
    phone: str
    password: str = Field(min_length=6, max_length=255)
    role: Literal["patient", "family", "doctor"]
    age: int | None = Field(default=None, ge=0, le=120)
    gender: Literal["male", "female"] | None = None
    language: Literal["uz", "ru", "en"] = "uz"
    timezone: str = "Asia/Tashkent"

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        if not PHONE_REGEX.match(value):
            raise ValueError("Phone must match +998XXXXXXXXX")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Invalid timezone") from exc
        return value


class UserLogin(BaseModel):
    phone: str
    password: str

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        if not PHONE_REGEX.match(value):
            raise ValueError("Phone must match +998XXXXXXXXX")
        return value


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=255)
    age: int | None = Field(default=None, ge=0, le=120)
    gender: Literal["male", "female"] | None = None
    language: Literal["uz", "ru", "en"] | None = None
    timezone: str | None = None
    privacy_mode: bool | None = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Invalid timezone") from exc
        return value


class TelegramUpdate(BaseModel):
    telegram_id: str = Field(min_length=1, max_length=255)


class TelegramLinkConfirm(BaseModel):
    code: str = Field(min_length=4, max_length=32)
    telegram_id: str = Field(min_length=1, max_length=255)


class InternalNotificationCreate(BaseModel):
    type: str = Field(min_length=1, max_length=50)
    channel: str = Field(min_length=1, max_length=50)
    message: str = Field(min_length=1)
    related_data: dict | None = None


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    phone: str
    telegram_id: str | None
    role: str
    age: int | None
    gender: str | None
    language: str
    timezone: str
    privacy_mode: bool
