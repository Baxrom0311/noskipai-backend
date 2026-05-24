"""Shared image utility functions used across routers."""
from __future__ import annotations

import base64
import binascii

from fastapi import HTTPException, status


def decode_image_payload(image_base64: str, max_bytes: int = 8_000_000) -> bytes:
    """Decode a base64-encoded image string, stripping data-URI prefix if present.

    Raises HTTPException on malformed data or oversized payloads.
    """
    raw = image_base64.strip()
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        image_bytes = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_IMAGE", "message": "Rasm base64 formati noto'g'ri", "details": {}},
        )
    if len(image_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "IMAGE_TOO_LARGE", "message": "Rasm hajmi 8MB dan oshmasin", "details": {}},
        )
    return image_bytes
