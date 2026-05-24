from __future__ import annotations

from pydantic import BaseModel, Field


class PillAuditRequest(BaseModel):
    image_base64: str = Field(min_length=20, max_length=12_000_000)
    mime_type: str = Field(default="image/jpeg", max_length=100)
    starting_count: int = Field(default=30, ge=1, le=1000)
