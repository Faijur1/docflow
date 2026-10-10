"""Proving control of the company's own email domain.

NOT GATED ON THE COMPANY BEING VERIFIED
---------------------------------------
Every other company route requires a verified company. These two must not: a
company is `pending_verification` precisely while this is being done, and
gating them would make the step impossible to take. Signing in is already
permitted for the same reason - so a person can be told they are waiting.

WHAT ACCEPTING A CODE DOES AND DOES NOT DO
------------------------------------------
It sets `verified_domain`, which was previously written by nobody, and marks
the signed-in person's address verified. It does not change `status`. Proving
a mailbox is not proving a company, and the response says so rather than
letting a caller infer that registration is complete.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.deps import CurrentCompany, RateLimitByCompany, get_audit_service, get_db_client
from app.core.config import settings
from app.schemas.verification import (
    DomainVerificationRequest,
    DomainVerificationResult,
    DomainVerificationSent,
)
from app.services.audit_service import AuditService
from app.services.domain_verification_service import DomainVerificationService
from app.services.notifications import NotificationSender, get_notification_sender

router = APIRouter()

# Each send is an email. Bounded per company even though the caller is
# authenticated, for the same reason consent requests are.
limit_domain_codes = RateLimitByCompany(
    limit=settings.RATE_LIMIT_DOMAIN_VERIFY_PER_HOUR,
    window_seconds=3600,
    bucket="domain_verify",
)


def get_domain_verification_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    notifier: Annotated[NotificationSender, Depends(get_notification_sender)],
) -> DomainVerificationService:
    return DomainVerificationService(db, audit, notifier)


VerifyDep = Annotated[
    DomainVerificationService, Depends(get_domain_verification_service)
]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.post(
    "/company/domain-verification/send",
    response_model=DomainVerificationSent,
    summary="Send a code to an address on the company's own domain",
    dependencies=[Depends(limit_domain_codes)],
)
def send_domain_code(
    payload: DomainVerificationRequest,
    request: Request,
    context: CurrentCompany,
    service: VerifyDep,
) -> DomainVerificationSent:
    """The address must be on the domain being proven.

    Sending the code anywhere else would prove control of a different mailbox,
    which is not the question. Defaults to the signed-in person's own address,
    since that is the one already on the claimed domain.
    """
    address = payload.send_to or context.user_email or ""

    result = service.issue(
        company_id=context.company_id,
        # Who acted, for the audit trail: a user id or an API key id, and the
        # context already knows which.
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        # Whose mailbox to mark verified, which only applies to a signed-in
        # person. A key has no address to confirm.
        company_user_id=context.user_id,
        sent_to=address,
        request_id=_request_id(request),
    )
    return DomainVerificationSent(**result)


@router.post(
    "/company/domain-verification",
    response_model=DomainVerificationResult,
    summary="Confirm the code and record the domain as proven",
    dependencies=[Depends(limit_domain_codes)],
)
def confirm_domain_code(
    payload: DomainVerificationRequest,
    request: Request,
    context: CurrentCompany,
    service: VerifyDep,
) -> DomainVerificationResult:
    """Sets verified_domain. Leaves the company waiting on a person.

    The returned company_status is the point of the response as much as the
    domain is: a caller that assumed "verified domain" meant "approved" would
    tell the user they are finished when they are not.
    """
    result = service.confirm(
        company_id=context.company_id,
        otp=payload.otp or "",
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        company_user_id=context.user_id,
        request_id=_request_id(request),
    )
    return DomainVerificationResult(**result)
