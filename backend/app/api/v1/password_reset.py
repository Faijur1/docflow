"""Password reset endpoints, shared by company users and platform admins.

ONE FLOW FOR BOTH ACCOUNT TYPES
-------------------------------
Separate /auth and /admin reset endpoints would let someone discover which kind
of account an address belongs to, simply by seeing which one accepted it. A
single flow that looks in both tables leaks nothing.

THE RESPONSE IS ALWAYS THE SAME
-------------------------------
request_reset returns 202 whether or not an account exists, with identical
wording. Matching the status code is not enough on its own: the "account
exists" path writes a row and sends an email, and that is measurably slower. So
the send is scheduled as a background task and the handler returns immediately
in both cases.

NOTE ON `def` RATHER THAN `async def`: these handlers hash with Argon2 and call
the database, both blocking. Declared `def`, FastAPI runs them in a threadpool.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Request, status

from app.api.deps import get_audit_service, get_db_client
from app.core.config import settings
from app.core.rate_limit import RateLimit
from app.schemas.password_reset import (
    PasswordResetConfirm,
    PasswordResetRequest,
    ResetAcknowledgement,
    ResetTokenStatus,
)
from app.services.audit_service import AuditService
from app.services.notifications import NotificationSender, get_notification_sender
from app.services.password_reset_service import (
    PasswordResetService,
    deliver_reset,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# Requesting a reset sends mail to an address the requester names, so an
# unthrottled endpoint is a way to use us to harass someone.
limit_reset_request = RateLimit(
    limit=settings.RATE_LIMIT_PASSWORD_RESET_PER_HOUR,
    window_seconds=3600,
    bucket="password_reset_request",
)
# Completing is guessing a 256-bit token, so this is belt-and-braces.
limit_reset_confirm = RateLimit(limit=20, window_seconds=3600, bucket="password_reset_confirm")

# The token is a URL path segment, constrained to exactly what
# secrets.token_urlsafe(32) produces.
TokenPath = Annotated[
    str, Path(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]{43}$")
]


def get_reset_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> PasswordResetService:
    return PasswordResetService(db, audit)


ResetDep = Annotated[PasswordResetService, Depends(get_reset_service)]


def _client_ip(request: Request) -> str | None:
    if settings.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


@router.post(
    "/request",
    response_model=ResetAcknowledgement,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a password reset link",
    dependencies=[Depends(limit_reset_request)],
)
def request_reset(
    payload: PasswordResetRequest,
    request: Request,
    background: BackgroundTasks,
    service: ResetDep,
    sender: Annotated[NotificationSender, Depends(get_notification_sender)],
) -> ResetAcknowledgement:
    """Start a reset. Always answers the same way.

    Whether or not the address belongs to an account, this returns 202 with
    identical wording. The email, if there is one to send, goes out after the
    response - so the two paths cannot be told apart by how long they take.
    """
    pending = service.request_reset(
        email=payload.email,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
        request_id=getattr(request.state, "request_id", None),
    )

    if pending is not None:
        background.add_task(deliver_reset, sender, pending)

    return ResetAcknowledgement()


@router.get(
    "/{token}",
    response_model=ResetTokenStatus,
    summary="Check whether a reset link is still usable",
)
def check_token(token: TokenPath, service: ResetDep) -> ResetTokenStatus:
    """Validate a link without spending it.

    Lets the page say "this link has expired" before someone chooses and types
    a new password, rather than after.
    """
    kind = service.check_token(token)
    return ResetTokenStatus(valid=True, account_type=kind)


@router.post(
    "/{token}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Set a new password",
    dependencies=[Depends(limit_reset_confirm)],
)
def confirm_reset(
    token: TokenPath,
    payload: PasswordResetConfirm,
    request: Request,
    service: ResetDep,
) -> None:
    """Spend the token and set the new password.

    Also clears any lockout and refuses every session issued before now, so a
    reset genuinely ends access held by whoever prompted it.
    """
    service.complete_reset(
        presented=token,
        new_password=payload.password,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
        request_id=getattr(request.state, "request_id", None),
    )
