"""Platform administration endpoints.

ACCESS MODEL
------------
Everything here requires a platform-admin session, which is a different
credential type from a company session and cannot be reached from any tenant
account. There is no route that grants admin rights - admins are created by the
CLI (`python -m app.jobs.create_admin`), which requires database credentials.

That is deliberate: verification is what allows a company to receive employees'
documents, so a compromised tenant account must not be able to escalate into
approving itself.

NOTE ON `def` RATHER THAN `async def`: these handlers hash with Argon2 and call
the database, both blocking. Declared `def`, FastAPI runs them in a threadpool.
"""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.api.deps import (
    CSRF_HEADER,
    CSRF_VALUE,
    AuthenticationError,
    CsrfError,
    get_audit_service,
    get_db_client,
    get_user_service,
)
from app.core.config import settings
from app.core.rate_limit import RateLimit
from app.core.sessions import (
    InvalidSessionError,
    cookie_name,
    cookie_settings,
    issue_session,
    read_session,
)
from app.schemas.admin import (
    AdminSessionResponse,
    CompanyDecisionRequest,
    CompanyDecisionResult,
    CompanyReview,
    CompanyReviewPage,
)
from app.schemas.session import LoginRequest
from app.services.admin_service import AdminService
from app.services.audit_service import AuditService
from app.services.user_service import UserService

logger = logging.getLogger(__name__)

router = APIRouter()

limit_admin_login = RateLimit(limit=10, window_seconds=300, bucket="admin_login")


def get_admin_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> AdminService:
    return AdminService(db, audit)


def require_admin(
    request: Request,
    user_service: Annotated[UserService, Depends(get_user_service)],
) -> dict:
    """Authenticate a platform admin from their own session cookie.

    A company-user token cannot satisfy this: read_session is told which kind of
    session to expect, and a token of the other kind is rejected outright.
    """
    raw = request.cookies.get(settings.ADMIN_COOKIE_NAME)
    if not raw:
        raise AuthenticationError

    try:
        claims = read_session(raw, expect="platform_admin")
    except InvalidSessionError:
        raise AuthenticationError from None

    admin = user_service.load_platform_admin(claims.subject_id)
    if admin is None:
        logger.warning("Admin session for a disabled or missing admin")
        raise AuthenticationError

    # Same cutoff as the company path: a password reset refuses every session
    # issued before it.
    from app.api.deps import _issued_before_cutoff

    if _issued_before_cutoff(claims.issued_at, admin.get("sessions_valid_from")):
        logger.info("Admin session refused: issued before the account cutoff")
        raise AuthenticationError

    # Same CSRF control as the company session: the cookie is sent
    # automatically, so a state-changing request must prove it came from our own
    # page.
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
            logger.warning("Rejected an admin %s without the CSRF header", request.method)
            raise CsrfError

    request.state.admin_id = str(admin["id"])
    return admin


CurrentAdmin = Annotated[dict, Depends(require_admin)]


# -----------------------------------------------------------------------------
# Sign in / out
# -----------------------------------------------------------------------------


@router.post(
    "/login",
    response_model=AdminSessionResponse,
    summary="Sign in as a platform admin",
    dependencies=[Depends(limit_admin_login)],
)
def admin_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    user_service: Annotated[UserService, Depends(get_user_service)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> AdminSessionResponse:
    admin = user_service.authenticate_platform_admin(
        email=payload.email, password=payload.password
    )

    token, claims = issue_session(kind="platform_admin", subject_id=admin.id)
    response.set_cookie(
        cookie_name("platform_admin"), token, **cookie_settings("platform_admin")
    )

    # An admin signing in is itself a privileged event worth recording.
    audit.record(
        actor_type="system",
        action="admin.session_started",
        entity_type="platform_admin",
        entity_id=admin.id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("User-Agent"),
        request_id=getattr(request.state, "request_id", None),
        metadata={"admin_id": str(admin.id), "session": claims.jti},
    )

    logger.info("Admin session started for %s", admin.id)
    return AdminSessionResponse(
        id=admin.id,
        email=admin.email,
        full_name=admin.full_name,
        expires_at=claims.expires_at,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Sign out")
def admin_logout(response: Response) -> None:
    attrs = cookie_settings("platform_admin")
    response.delete_cookie(
        cookie_name("platform_admin"),
        path=attrs["path"],
        domain=attrs.get("domain"),
        httponly=True,
        secure=attrs["secure"],
        samesite="strict",
    )


@router.get(
    "/session",
    response_model=AdminSessionResponse,
    summary="Describe the current admin session",
)
def admin_session(admin: CurrentAdmin) -> AdminSessionResponse:
    return AdminSessionResponse(
        id=UUID(admin["id"]),
        email=admin["email"],
        full_name=admin["full_name"],
        expires_at=None,
    )


# -----------------------------------------------------------------------------
# Company review
# -----------------------------------------------------------------------------


@router.get(
    "/companies",
    response_model=CompanyReviewPage,
    summary="List companies for review",
)
def list_companies(
    admin: CurrentAdmin,
    service: Annotated[AdminService, Depends(get_admin_service)],
    status_filter: Annotated[str | None, Query(alias="status", max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CompanyReviewPage:
    """Companies awaiting a decision, newest first.

    Defaults to the pending queue, which is what an admin opens this for.
    """
    rows, total = service.list_companies(
        status=status_filter or "pending_verification", limit=limit, offset=offset
    )
    return CompanyReviewPage(
        companies=[CompanyReview(**row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/companies/{company_id}",
    response_model=CompanyReview,
    summary="Review one company",
)
def get_company(
    company_id: UUID,
    admin: CurrentAdmin,
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> CompanyReview:
    """Full registration detail plus the history of decisions made about it."""
    return CompanyReview(**service.get_company(company_id))


@router.post(
    "/companies/{company_id}/decision",
    response_model=CompanyDecisionResult,
    summary="Approve, reject, suspend or reinstate a company",
)
def decide_company(
    company_id: UUID,
    payload: CompanyDecisionRequest,
    request: Request,
    admin: CurrentAdmin,
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> CompanyDecisionResult:
    """Record a verification decision.

    A rejection or suspension without a written reason is refused - by this
    service and, independently, by a database constraint. The decision is
    written to an append-only table naming the admin, and to the audit chain.
    """
    return CompanyDecisionResult(
        **service.decide(
            company_id=company_id,
            admin_id=UUID(admin["id"]),
            decision=payload.decision,
            reason=payload.reason,
            evidence=payload.evidence,
            request_id=getattr(request.state, "request_id", None),
        )
    )
