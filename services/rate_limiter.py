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
        self._requests: dict[int | str, list[float]] = defaultdict(list)
        self._lock = Lock()

    def check(self, key: int | str) -> None:
        now = time.time()
        cutoff = now - self._window
        with self._lock:
            timestamps = self._requests[key]
            self._requests[key] = [t for t in timestamps if t > cutoff]
            if len(self._requests[key]) >= self._max:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={"code": "RATE_LIMITED", "message": "So'rovlar limiti oshdi. 1 daqiqa kuting.", "details": {}},
                )
            self._requests[key].append(now)


ai_chat_limiter = RateLimiter(max_requests=20, window_seconds=60)

# Pre-auth brute-force protection for POST /auth/login. Kept as two separate
# buckets: a tight per-phone limit (stops repeated guesses against one
# account) and a looser per-IP limit (stops one client from spraying many
# phone numbers).
login_phone_limiter = RateLimiter(max_requests=5, window_seconds=60)
login_ip_limiter = RateLimiter(max_requests=20, window_seconds=60)
