"""Inviting a colleague, and accepting an invitation.

TWO AUDIENCES, TWO POSTURES
---------------------------
Creating an invitation is done by an authenticated admin of a verified
company. Accepting one is done by somebody with no account, holding a token
from an email - so those routes are unauthenticated, rate limited by address,
and answer the same way whether a token is expired, already used, superseded
or never existed.

WHY A VERIFIED COMPANY ONLY
---------------------------
An invitation is an email to an arbitrary address, which is the shape of harm
H-2 was about. An unverified company cannot do anything else on the platform,
so letting it send mail through us before we have accepted it would be a spam
channel with no legitimate use. The design note said invites could be issued
while pending; this is a deliberate change from it.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, status

from app.api.deps import (
    CurrentCompany,
    RateLimitByCompany,
    RequireScope,
    get_audit_service,
    get_db_client,
    require_verified_company,
)
from app.core.config import settings
from app.core.rate_limit import RateLimit
from app.schemas.invite import (
    InviteAcceptedResponse,
    InviteListResponse,
    InviteSummary,
    InviteCreateRequest,
    InviteCreatedResponse,
    InvitePasswordRequest,
    InvitePublic,
    OtpSentResponse,
    OtpSubmitRequest,
)
from app.services.audit_service import AuditService
from app.services.invite_service import InviteService
from app.services.notifications import NotificationSender, get_notification_sender

router = APIRouter()

limit_invites = RateLimitByCompany(
    limit=settings.RATE_LIMIT_INVITE_PER_HOUR,
    window_seconds=3600,
    bucket="invite_create",
)

# Keyed by IP, not by company: the caller here has no account yet. This bounds
# someone working through guessed tokens, which the neutral 404 alone does not.
limit_invite_accept = RateLimit(
    limit=30, window_seconds=3600, bucket="invite_accept"
)

# The token is a URL path segment, constrained to exactly the shape
# secrets.token_urlsafe produces, so anything else is refused before it reaches
# a database query.
TokenPath = Annotated[str, Path(min_length=32, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


def get_invite_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    notifier: Annotated[NotificationSender, Depends(get_notification_sender)],
) -> InviteService:
    return InviteService(db, audit, notifier)


InviteDep = Annotated[InviteService, Depends(get_invite_service)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


# -----------------------------------------------------------------------------
# For the company
# -----------------------------------------------------------------------------


@router.get(
    "/invites",
    response_model=InviteListResponse,
    summary="List invitations this company has issued",
    dependencies=[Depends(require_verified_company)],
)
def list_invites(
    context: Annotated[CurrentCompany, Depends(RequireScope("users:manage"))],
    service: InviteDep,
) -> InviteListResponse:
    """Same gate as sending one.

    Without this an admin cannot see who has been invited, which invitations
    are still outstanding, or whether somebody is stuck between setting a
    password and entering the code - the state the live test of step 2 landed
    in. The response carries no token and no code.
    """
    return InviteListResponse(
        invites=[
            InviteSummary(**row) for row in service.list_invites(context.company_id)
        ]
    )


@router.post(
    "/invites",
    response_model=InviteCreatedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Invite someone to this company's account",
    dependencies=[Depends(limit_invites), Depends(require_verified_company)],
)
def create_invite(
    payload: InviteCreateRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("users:manage"))],
    service: InviteDep,
) -> InviteCreatedResponse:
    """Send an invitation. Always answers the same way.

    An address that already has an account produces no invitation and this
    same response. Emails are unique across the whole platform, so reporting
    "that person already has an account" would tell one company who works at
    another - and the inviter, who is not the attacker here, gains nothing
    from knowing.

    202 rather than 201: what exists afterwards is an invitation, not the
    colleague's account. That is created when they accept.
    """
    service.create_invite(
        company_id=context.company_id,
        email=payload.email,
        full_name=payload.full_name,
        role=payload.role,
        location_id=payload.location_id,
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        # The person, not the credential. None for an API key, which has
        # nobody behind it to name as the inviter.
        invited_by=context.user_id,
        inviter_name=context.user_email,
        company_name=context.company_name,
        request_id=_request_id(request),
    )
    return InviteCreatedResponse()


# -----------------------------------------------------------------------------
# For the invitee, who has no account yet
# -----------------------------------------------------------------------------


@router.get(
    "/invites/{token}",
    response_model=InvitePublic,
    summary="What this invitation is for",
    dependencies=[Depends(limit_invite_accept)],
)
def describe_invite(token: TokenPath, service: InviteDep) -> InvitePublic:
    """Enough to render the page: the company, the role, and their own address.

    Their own address, so they can see the invitation was addressed to them
    rather than forwarded by someone else.
    """
    return InvitePublic(**service.describe_invite(token=token))


@router.post(
    "/invites/{token}/password",
    response_model=OtpSentResponse,
    summary="Choose a password and receive a confirmation code",
    dependencies=[Depends(limit_invite_accept)],
)
def set_invite_password(
    token: TokenPath,
    payload: InvitePasswordRequest,
    service: InviteDep,
) -> OtpSentResponse:
    """No account exists yet, and none is created here.

    The password is held against the invitation until the code confirms the
    mailbox. Creating the account now would occupy the address on the strength
    of a link alone.
    """
    return OtpSentResponse(**service.set_password(token=token, password=payload.password))


@router.post(
    "/invites/{token}/confirm",
    response_model=InviteAcceptedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Confirm the code and create the account",
    dependencies=[Depends(limit_invite_accept)],
)
def confirm_invite(
    token: TokenPath,
    payload: OtpSubmitRequest,
    request: Request,
    service: InviteDep,
) -> InviteAcceptedResponse:
    """201 here, because this is where the account comes into existence.

    The invitation is consumed in the same operation, and the database refuses
    a second consumption - so a replayed request cannot produce a second
    account or reopen a used link.
    """
    user = service.confirm(
        token=token, otp=payload.otp, request_id=_request_id(request)
    )
    return InviteAcceptedResponse(
        email=user["email"], full_name=user["full_name"], role=user["role"]
    )
