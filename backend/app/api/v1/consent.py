"""Consent endpoints.

Two audiences share this router, with different authentication:

  * Company endpoints authenticate with an API key and are tenant-scoped.
  * Employee endpoints authenticate with the consent token in the URL path.
    They are public, heavily rate-limited, and disclose the minimum needed to
    make an informed decision.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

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
from app.schemas.consent import (
    ConsentDecisionRequest,
    ConsentDeclinedResponse,
    ConsentNoticeResponse,
    ConsentRecordResponse,
    ConsentRequestCreate,
    ConsentRequestCreated,
    ConsentStatusResponse,
    OtpSendResponse,
    WithdrawalRequestCreate,
)
from app.services.audit_service import AuditService
from app.services.consent_service import ConsentService
from app.services.notifications import NotificationSender, get_notification_sender

# NOTE ON `def` RATHER THAN `async def`
# ------------------------------------
# These handlers call the Supabase client and (for consent) an HTTP mailer, both
# of which are synchronous and block. Declared `async def`, that blocking work
# runs ON the event loop, so one slow database or email call stalls every other
# request in the process - acutely bad on a single free-tier worker.
# Declared `def`, FastAPI runs them in a threadpool and the loop stays free.
# The same applies to dependencies that authenticate, which hash with Argon2.

router = APIRouter()

# Employee-facing endpoints are unauthenticated until the OTP is verified, so
# they carry their own tight budgets. Verification is the tightest: it is the
# endpoint an attacker would use to guess an OTP.
limit_consent_read = RateLimit(limit=30, window_seconds=60, bucket="consent_read")
limit_otp_send = RateLimit(limit=5, window_seconds=300, bucket="consent_otp_send")
limit_otp_verify = RateLimit(limit=10, window_seconds=300, bucket="consent_verify")
limit_withdrawal = RateLimit(limit=5, window_seconds=3600, bucket="consent_withdraw")

# Keyed by the authenticated company, not by IP: the caller here is known,
# and an API client can change egress address whenever it likes. This bounds
# one company across ALL its transfers - the per-transfer ceiling that
# protects an individual employee lives in the service, where it can be
# counted durably rather than in this process's memory.
limit_consent_requests = RateLimitByCompany(
    limit=settings.RATE_LIMIT_CONSENT_REQUEST_PER_HOUR,
    window_seconds=3600,
    bucket="consent_request",
)

# The consent token is a URL path segment, so it is constrained to the exact
# shape secrets.token_urlsafe(32) produces. Anything else is rejected before it
# reaches a database query.
TokenPath = Annotated[str, Path(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]{43}$")]


def get_consent_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    notifier: Annotated[NotificationSender, Depends(get_notification_sender)],
) -> ConsentService:
    return ConsentService(db, audit, notifier)


ConsentDep = Annotated[ConsentService, Depends(get_consent_service)]


def _client_ip(request: Request) -> str | None:
    if settings.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


# -----------------------------------------------------------------------------
# Company-facing
# -----------------------------------------------------------------------------


@router.post(
    "/requests",
    response_model=ConsentRequestCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Ask an employee for consent on a transfer",
    dependencies=[Depends(require_verified_company), Depends(limit_consent_requests)],
)
def create_consent_request(
    payload: ConsentRequestCreate,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("consents:write"))],
    service: ConsentDep,
) -> ConsentRequestCreated:
    """Issue a consent request for a transfer this company is a party to.

    The response deliberately excludes the consent token. The token goes to the
    employee only - a company able to read it could grant consent on the
    employee's behalf, which would defeat the entire mechanism.
    """
    token_row, _plaintext = service.create_consent_request(
        transfer_id=payload.transfer_id,
        requesting_company_id=context.company_id,
        channel=payload.channel,
        actor_id=context.actor_id,
        request_id=getattr(request.state, "request_id", None),
    )

    employee = service.get_employee_for_token(token_row["employee_ref_id"])

    return ConsentRequestCreated(
        transfer_id=payload.transfer_id,
        consent_token_id=UUID(token_row["id"]),
        sent_to=ConsentService.masked_destination(employee),
        expires_at=token_row["expires_at"],
    )


@router.get(
    "/status/{transfer_id}",
    response_model=ConsentStatusResponse,
    summary="Check consent status for a transfer",
    dependencies=[Depends(require_verified_company)],
)
def get_consent_status(
    transfer_id: UUID,
    context: Annotated[CurrentCompany, Depends(RequireScope("consents:read"))],
    service: ConsentDep,
) -> ConsentStatusResponse:
    """Consent state for a transfer. Only the two companies party to it may ask."""
    return ConsentStatusResponse(
        **service.get_consent_status(
            transfer_id=transfer_id, requesting_company_id=context.company_id
        )
    )


# -----------------------------------------------------------------------------
# Employee-facing
# -----------------------------------------------------------------------------


@router.get(
    "/{token}",
    response_model=ConsentNoticeResponse,
    summary="Read the consent notice",
    dependencies=[Depends(limit_consent_read)],
)
def read_consent_notice(
    token: TokenPath,
    service: ConsentDep,
) -> ConsentNoticeResponse:
    """Show the employee what is being asked, before any identity check.

    No OTP is required here on purpose: a person must be able to read what they
    are being asked to agree to before being asked to prove who they are.
    """
    resolved, notice, version = service.get_notice(token)

    return ConsentNoticeResponse(
        transfer_id=UUID(resolved.transfer["id"]),
        employee_name=resolved.employee["full_name"],
        from_company=resolved.from_company["legal_name"],
        to_company=resolved.to_company["legal_name"],
        requested_documents=resolved.transfer["requested_documents"],
        notice_text=notice,
        notice_version=version,
        notice_language="en",
        expires_at=resolved.token["expires_at"],
        otp_destination=ConsentService.masked_destination(resolved.employee),
        purpose=resolved.token["purpose"],
    )


@router.post(
    "/{token}/otp",
    response_model=OtpSendResponse,
    summary="Send a one-time password",
    dependencies=[Depends(limit_otp_send)],
)
def send_consent_otp(
    token: TokenPath,
    service: ConsentDep,
) -> OtpSendResponse:
    """Deliver an OTP to the employee's registered address."""
    destination, expires_at, remaining = service.send_otp(token)
    return OtpSendResponse(
        sent_to=destination, expires_at=expires_at, sends_remaining=remaining
    )


@router.post(
    "/{token}/decision",
    response_model=ConsentRecordResponse | ConsentDeclinedResponse,
    summary="Grant, narrow, or refuse consent",
    dependencies=[Depends(limit_otp_verify)],
)
def submit_consent_decision(
    token: TokenPath,
    payload: ConsentDecisionRequest,
    request: Request,
    service: ConsentDep,
) -> ConsentRecordResponse | ConsentDeclinedResponse:
    """Verify the OTP and record the decision.

    Granting writes an immutable, hash-chained consent record. Declining writes
    none - there is no consent to evidence - but is audited and closes the
    transfer.
    """
    result = service.record_decision(
        presented_token=token,
        otp=payload.otp,
        decision=payload.decision,
        scope_documents=payload.scope_documents,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
        request_id=getattr(request.state, "request_id", None),
    )

    if result.declined:
        return ConsentDeclinedResponse(transfer_id=result.transfer_id)

    consent = result.consent
    return ConsentRecordResponse(
        consent_id=UUID(consent["id"]),
        transfer_id=UUID(consent["transfer_id"]),
        kind=consent["kind"],
        scope_documents=consent["scope_documents"],
        granted_at=consent["granted_at"],
        expires_at=consent.get("expires_at"),
        notice_version=consent["consent_text_version"],
        record_hash=consent["record_hash"],
    )


@router.post(
    "/withdrawals",
    response_model=ConsentRequestCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Begin withdrawing consent",
    dependencies=[Depends(limit_withdrawal)],
)
def request_withdrawal(
    payload: WithdrawalRequestCreate,
    request: Request,
    service: ConsentDep,
) -> ConsentRequestCreated:
    """Start a withdrawal, employee-initiated.

    DPDP s.6(6) requires withdrawal to be as easy as granting, so this uses the
    same token-and-OTP flow with no additional hurdles.
    """
    token_row, _plaintext = service.create_withdrawal_request(
        transfer_id=payload.transfer_id,
        email=payload.email,
        request_id=getattr(request.state, "request_id", None),
    )

    employee = service.get_employee_for_token(token_row["employee_ref_id"])

    return ConsentRequestCreated(
        transfer_id=payload.transfer_id,
        consent_token_id=UUID(token_row["id"]),
        sent_to=ConsentService.masked_destination(employee),
        expires_at=token_row["expires_at"],
    )
