"""Simple in-memory rate limiter for AI endpoints."""
from __future__ import annotations

import time
from collections import defaultdict
from threading import Lock

from fastapi import HTTPException, status


class RateLimiter:
    """Token-bucket style per-user rate limiter."""

    def __init__(self, max_requests: int = 20, window_seconds: int = 60):
        self._max = max_requests
        self._window = window_seconds
        self._requests: dict[int, list[float]] = defaultdict(list)
        self._lock = Lock()

    def check(self, user_id: int) -> None:
        now = time.time()
        cutoff = now - self._window
        with self._lock:
            timestamps = self._requests[user_id]
            self._requests[user_id] = [t for t in timestamps if t > cutoff]
            if len(self._requests[user_id]) >= self._max:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={"code": "RATE_LIMITED", "message": "So'rovlar limiti oshdi. 1 daqiqa kuting.", "details": {}},
                )
            self._requests[user_id].append(now)


ai_chat_limiter = RateLimiter(max_requests=20, window_seconds=60)
