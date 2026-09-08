"""Aggregates all v1 routers.

Service routers (auth, consent, transfer, documents, audit) are registered here
as they are implemented.
"""

from fastapi import APIRouter

from app.api.v1 import audit, auth, consent, health, internal, transfers

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(consent.router, prefix="/consent", tags=["consent"])
api_router.include_router(transfers.router, prefix="/transfers", tags=["transfers"])
api_router.include_router(audit.router, prefix="/audit", tags=["audit"])
api_router.include_router(internal.router, prefix="/internal", tags=["internal"])
