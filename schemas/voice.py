from __future__ import annotations

from pydantic import BaseModel, Field


class VoiceChatRequest(BaseModel):
    audio_base64: str = Field(min_length=20, max_length=16_000_000)
    mime_type: str = Field(default="audio/ogg", max_length=100)


class VoiceChatResponse(BaseModel):
    transcript: str
    reply: str
    voice_base64: str | None = None
    voice_mime_type: str | None = None
