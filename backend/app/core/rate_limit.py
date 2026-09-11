"""In-process rate limiting.

SCOPE AND LIMITS
----------------
This is a fixed-window counter held in this process's memory. That is the right
amount of machinery for a single Render instance, and it is honest protection
against credential stuffing and registration spam from one source.

It is NOT sufficient once you run more than one instance: each process keeps its
own counters, so N instances permit N times the configured budget. When you
scale beyond one worker, move this to Redis (or Supabase) with the same
interface - the dependency signature below is designed not to change.

Counters also reset on restart. That is acceptable for abuse control; it would
not be acceptable for anything with billing or legal consequences.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from fastapi import Request, status
from fastapi.responses import JSONResponse

from app.core.config import settings


@dataclass
class _Window:
    count: int = 0
    resets_at: float = 0.0


# Every limiter built in this process. Exists so a test suite can reset the
# counters between tests: the limiters are module-level singletons, so without
# this one test exhausting a budget silently changes the outcome of the next.
_INSTANCES: list["FixedWindowLimiter"] = []


def reset_all_limiters() -> None:
    """Clear every limiter's counters. For tests only."""
    for limiter in _INSTANCES:
        with limiter._lock:  # noqa: SLF001 - same module
            limiter._buckets.clear()
            limiter._last_cleanup = 0.0


@dataclass
class FixedWindowLimiter:
    """Fixed-window counter keyed by an arbitrary string."""

    limit: int
    window_seconds: int
    _buckets: dict[str, _Window] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Housekeeping so a long-running process does not accumulate dead keys.
    _last_cleanup: float = 0.0

    def __post_init__(self) -> None:
        _INSTANCES.append(self)

    def check(self, key: str) -> tuple[bool, int]:
        """Record a hit. Returns (allowed, seconds_until_reset)."""
        now = time.monotonic()
        with self._lock:
            self._maybe_cleanup(now)

            window = self._buckets.get(key)
            if window is None or window.resets_at <= now:
                window = _Window(count=0, resets_at=now + self.window_seconds)
                self._buckets[key] = window

            window.count += 1
            retry_after = max(1, int(window.resets_at - now))
            return window.count <= self.limit, retry_after

    def _maybe_cleanup(self, now: float) -> None:
        """Drop expired buckets, at most once per window. Caller holds the lock."""
        if now - self._last_cleanup < self.window_seconds:
            return
        self._last_cleanup = now
        expired = [k for k, w in self._buckets.items() if w.resets_at <= now]
        for key in expired:
            del self._buckets[key]


def client_identifier(request: Request) -> str:
    """Best-effort client identity for rate limiting.

    X-Forwarded-For is trusted ONLY when TRUST_PROXY_HEADERS is set, because a
    client can otherwise spoof it and trivially reset its own budget. Render
    overwrites the header at its edge, which is what makes trusting it safe
    there and unsafe when running directly exposed.
    """
    if settings.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            # Left-most entry is the original client; the rest are proxies.
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def RateLimit(limit: int, window_seconds: int, bucket: str):
    """Build a FastAPI dependency enforcing one limiter, keyed by client identity.

    This is a closure factory rather than a callable class on purpose. FastAPI
    resolves a dependency's type hints via its __globals__, which a class
    instance does not have - so with postponed annotation evaluation a callable
    instance's `request: Request` parameter is misread as a request body field.
    A plain function has __globals__ and resolves correctly.
    """
    limiter = FixedWindowLimiter(limit=limit, window_seconds=window_seconds)

    def dependency(request: Request) -> None:
        key = f"{bucket}:{client_identifier(request)}"
        allowed, retry_after = limiter.check(key)
        if not allowed:
            raise RateLimitExceeded(retry_after)

    return dependency


class RateLimitExceeded(Exception):
    """Raised when a caller exhausts its budget for a window."""

    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after
        super().__init__("Rate limit exceeded")


def rate_limit_exception_handler(
    request: Request, exc: RateLimitExceeded
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "")
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={
            "error": {
                "message": "Too many requests. Please retry later.",
                "request_id": request_id,
            }
        },
        headers={"Retry-After": str(exc.retry_after)},
    )


# --- Shared limiter instances -------------------------------------------------
# Defined at import time so all requests share one set of counters.

limit_registration = RateLimit(
    limit=settings.RATE_LIMIT_REGISTER_PER_HOUR,
    window_seconds=3600,
    bucket="register",
)

limit_authentication = RateLimit(
    limit=settings.RATE_LIMIT_AUTH_PER_MINUTE,
    window_seconds=60,
    bucket="auth",
)
