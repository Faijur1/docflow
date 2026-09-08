"""Sign-in and sign-out for people.

The session token is set as an HttpOnly cookie and never returned in a response
body. A body value could be read by script and stored somewhere an XSS can
reach; a cookie the browser attaches automatically cannot.

NOTE ON `def` RATHER THAN `async def`: these handlers hash with Argon2 and call
the database, both blocking. Declared `def`, FastAPI runs them in a threadpool.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import (
    CurrentCompany,
    get_audit_service,
    get_user_service,
)
from app.core.rate_limit import RateLimit
from app.core.sessions import cookie_name, cookie_settings, issue_session
from app.schemas.session import (
    LoginRequest,
    SessionResponse,
    SessionUser,
)
from app.services.audit_service import AuditService
from app.services.user_service import UserService

logger = logging.getLogger(__name__)

router = APIRouter()

# Sign-in is the endpoint an attacker brute-forces, so it gets its own tight
# budget on top of the per-account lockout. The two protect different things:
# the lockout guards one account, this guards the endpoint against spraying many
# accounts with one common password.
limit_login = RateLimit(limit=10, window_seconds=300, bucket="login")


@router.post(
    "/login",
    response_model=SessionResponse,
    summary="Sign in as a company user",
    dependencies=[Depends(limit_login)],
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    user_service: Annotated[UserService, Depends(get_user_service)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> SessionResponse:
    """Verify a password and start a session.

    Succeeds even for an unverified company: a person must be able to sign in to
    see that they are waiting for approval. What they cannot do is act - every
    endpoint that moves employee data is behind RequireVerifiedCompany.
    """
    user = user_service.authenticate_company_user(
        email=payload.email, password=payload.password
    )

    token, claims = issue_session(
        kind="company_user",
        subject_id=user.id,
        company_id=user.company_id,
        role=user.role,
    )

    response.set_cookie(
        cookie_name("company_user"), token, **cookie_settings("company_user")
    )

    audit.record(
        actor_type="company_user",
        actor_id=user.id,
        company_id=user.company_id,
        action="session.started",
        entity_type="company_user",
        entity_id=user.id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("User-Agent"),
        request_id=getattr(request.state, "request_id", None),
        # The session id, not the token. Enough to correlate activity, useless
        # as a credential.
        metadata={"session": claims.jti},
    )

    logger.info("Session started for user %s", user.id)
    return SessionResponse(
        user=SessionUser(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
        ),
        company_id=user.company_id,
        company_name=user.company_name or "",
        company_status=user.company_status or "unknown",
        expires_at=claims.expires_at,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out",
)
def logout(response: Response) -> None:
    """Clear the session cookie.

    Deliberately unauthenticated: signing out must work even from an expired or
    unrecognised session, and refusing would leave a stale cookie in place.
    """
    attrs = cookie_settings("company_user")
    response.delete_cookie(
        cookie_name("company_user"),
        path=attrs["path"],
        domain=attrs.get("domain"),
        httponly=True,
        secure=attrs["secure"],
        samesite="strict",
    )


@router.get(
    "/session",
    response_model=SessionResponse,
    summary="Describe the current session",
)
def read_session_endpoint(context: CurrentCompany) -> SessionResponse:
    """What the portal calls on load to decide whether someone is signed in.

    Works for an API key too, in which case the user block is absent - the
    portal only ever uses the session path, but the endpoint does not need to
    care which credential arrived.
    """
    return SessionResponse(
        user=(
            SessionUser(
                id=context.user_id,
                email=context.user_email or "",
                full_name="",
                role=context.role or "",
            )
            if context.user_id
            else None
        ),
        company_id=context.company_id,
        company_name=context.company_name,
        company_status=context.company_status,
        expires_at=None,
    )
