"""Health and readiness endpoints.

Deliberately unauthenticated but information-free: they reveal no versions,
dependencies, or environment details that would help an attacker.
"""

from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    timestamp: datetime


@router.get("/health", response_model=HealthResponse, summary="Liveness probe")
async def health() -> HealthResponse:
    """Return OK if the process is running and able to serve requests."""
    return HealthResponse(status="ok", timestamp=datetime.now(timezone.utc))
