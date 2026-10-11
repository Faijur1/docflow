"""Aggregates all v1 routers.

Service routers (auth, consent, transfer, documents, audit) are registered here
as they are implemented.
"""

from fastapi import APIRouter

from app.api.v1 import (
    admin,
    audit,
    auth,
    consent,
    domain_verification,
    employees,
    health,
    internal,
    invites,
    locations,
    password_reset,
    sessions,
    transfers,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(sessions.router, prefix="/auth", tags=["auth"])
api_router.include_router(invites.router, prefix="/auth", tags=["invites"])
api_router.include_router(
    domain_verification.router, prefix="/auth", tags=["verification"]
)
api_router.include_router(
    password_reset.router, prefix="/auth/password-reset", tags=["auth"]
)
api_router.include_router(consent.router, prefix="/consent", tags=["consent"])
api_router.include_router(transfers.router, prefix="/transfers", tags=["transfers"])
api_router.include_router(
    locations.router, prefix="/companies", tags=["locations"]
)
api_router.include_router(audit.router, prefix="/audit", tags=["audit"])
api_router.include_router(
    employees.router, prefix="/employees", tags=["employees"]
)
api_router.include_router(admin.router, prefix="/admin", tags=["admin"])
api_router.include_router(internal.router, prefix="/internal", tags=["internal"])
