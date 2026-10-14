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
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import (
    get_db_client,
    require_verified_company,
    RequireScope,
    CurrentCompany,
    get_audit_service,
    get_user_service,
)
from app.core.rate_limit import RateLimit
from app.core.sessions import cookie_name, cookie_settings, issue_session
from app.schemas.session import (
    CompanyUserDisabledRequest,
    CompanyUserUpdateRequest,
    CompanyUserListResponse,
    CompanyUserPublic,
    LoginRequest,
    SessionResponse,
    SessionUser,
)
from app.services.audit_service import AuditService
from app.services.team_service import TeamService
from app.services.user_service import UserService

logger = logging.getLogger(__name__)

router = APIRouter()

# Sign-in is the endpoint an attacker brute-forces, so it gets its own tight
# budget on top of the per-account lockout. The two protect different things:
# the lockout guards one account, this guards the endpoint against spraying many
# accounts with one common password.
limit_login = RateLimit(limit=10, window_seconds=300, bucket="login")


def get_team_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> TeamService:
    return TeamService(db, audit)


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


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
            location_id=user.location_id,
            location_name=user.location_name,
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
def read_session_endpoint(
    context: CurrentCompany,
    user_service: Annotated[UserService, Depends(get_user_service)],
) -> SessionResponse:
    """What the portal calls on load to decide whether someone is signed in.

    Works for an API key too, in which case the user block is absent - the
    portal only ever uses the session path, but the endpoint does not need to
    care which credential arrived.

    The user row is loaded rather than assembled from the context alone.
    AuthContext carries no full_name, so this previously returned an empty
    string on every reload: the shell had a name immediately after signing in
    and lost it on refresh. The branch name needs a lookup regardless.
    """
    profile = (
        user_service.load_company_user(context.user_id) if context.user_id else None
    )
    location_id = (profile or {}).get("location_id")

    return SessionResponse(
        user=(
            SessionUser(
                id=context.user_id,
                email=context.user_email or "",
                full_name=(profile or {}).get("full_name") or "",
                role=context.role or "",
                location_id=location_id,
                location_name=(
                    user_service.branch_name(context.company_id, UUID(location_id))
                    if location_id
                    else None
                ),
            )
            if context.user_id
            else None
        ),
        company_id=context.company_id,
        company_name=context.company_name,
        company_status=context.company_status,
        expires_at=None,
    )


@router.get(
    "/users",
    response_model=CompanyUserListResponse,
    summary="List the people with an account at this company",
    dependencies=[Depends(require_verified_company)],
)
def list_company_users(
    context: Annotated[CurrentCompany, Depends(RequireScope("users:manage"))],
    user_service: Annotated[UserService, Depends(get_user_service)],
) -> CompanyUserListResponse:
    """Same gate as inviting somebody: `users:manage`, so owner and admin only.

    A member must not have this. It lists every colleague with their branch,
    which is the cross-branch picture that transfer routing exists to withhold
    from them - obtaining it from a different endpoint is how C-1 happened.
    """
    return CompanyUserListResponse(
        users=[
            CompanyUserPublic(**row)
            for row in user_service.list_company_users(context.company_id)
        ]
    )


@router.patch(
    "/users/{user_id}",
    response_model=CompanyUserPublic,
    summary="Change a colleague's role or branch",
    dependencies=[Depends(require_verified_company)],
)
def update_company_user(
    user_id: UUID,
    payload: CompanyUserUpdateRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("users:manage"))],
    team: Annotated[TeamService, Depends(get_team_service)],
) -> CompanyUserPublic:
    """Owner/admin only, and never for the owner's own role.

    A branch change decides which employees' documents this person can see,
    so it is audited with the branch ids on both sides. The branch must be
    this company's own and still open - another company's would scope them to
    rows they can never see, and the mismatch would surface only as an empty
    queue.
    """
    return CompanyUserPublic(
        **team.update_company_user(
            user_id=user_id,
            company_id=context.company_id,
            actor_type=context.actor_type,
            actor_id=context.actor_id,
            # Who is doing it, so the service can refuse self-demotion. None
            # for an API key, which cannot be the person it would lock out.
            acting_user_id=context.user_id,
            role=payload.role,
            location_id=payload.location_id,
            # "Set it to nothing" versus "leave it alone": the two are
            # indistinguishable from the value, so presence is what decides.
            change_location="location_id" in payload.model_fields_set,
            request_id=_request_id(request),
        )
    )


@router.put(
    "/users/{user_id}/disabled",
    response_model=CompanyUserPublic,
    summary="Stop or restore a colleague's access",
    dependencies=[Depends(require_verified_company)],
)
def set_company_user_disabled(
    user_id: UUID,
    payload: CompanyUserDisabledRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("users:manage"))],
    team: Annotated[TeamService, Depends(get_team_service)],
) -> CompanyUserPublic:
    """Takes effect on the next request, not the next sign-in.

    The user row is re-read on every request and a disabled account resolves
    to nothing, so an open session stops working immediately.

    The owner cannot be disabled and nobody can disable themselves: either
    would lock a company out of its own account from inside the page doing it.
    """
    return CompanyUserPublic(
        **team.set_company_user_disabled(
            user_id=user_id,
            company_id=context.company_id,
            disabled=payload.disabled,
            actor_type=context.actor_type,
            actor_id=context.actor_id,
            acting_user_id=context.user_id,
            reason=payload.reason,
            request_id=_request_id(request),
        )
    )
