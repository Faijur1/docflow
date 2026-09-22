"""Audit trail and chain verification endpoints.

Read-only. Nothing in this router writes to audit_log or consents, except the
one deliberate exception noted below: oversight access is itself recorded, so
that a privileged reader cannot look without leaving a trace.
"""

from __future__ import annotations

import hmac
import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status

from app.api.deps import (
    AuthenticationError,
    CurrentCompany,
    get_audit_service,
    get_db_client,
    require_verified_company,
    RequireScope,
)
from app.core.config import settings
from app.core.rate_limit import RateLimit
from app.schemas.audit import (
    AuditEntryPublic,
    AuditPage,
    AuditPageOversight,
    AuditQueryParams,
    ChainVerificationResponse,
    ConsentRecordVerification,
)
from app.services.audit_query import AuditQueryService, AuditScope
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)

# NOTE ON `def` RATHER THAN `async def`
# ------------------------------------
# These handlers call the Supabase client and (for consent) an HTTP mailer, both
# of which are synchronous and block. Declared `async def`, that blocking work
# runs ON the event loop, so one slow database or email call stalls every other
# request in the process - acutely bad on a single free-tier worker.
# Declared `def`, FastAPI runs them in a threadpool and the loop stays free.
# The same applies to dependencies that authenticate, which hash with Argon2.

router = APIRouter()

# Chain verification walks entire tables, so it is deliberately expensive to
# call repeatedly. A regulator needs it occasionally, never in a loop.
limit_verification = RateLimit(limit=10, window_seconds=3600, bucket="chain_verify")


def get_audit_query_service(
    db: Annotated[object, Depends(get_db_client)],
) -> AuditQueryService:
    return AuditQueryService(db)


QueryDep = Annotated[AuditQueryService, Depends(get_audit_query_service)]


def require_oversight(
    request: Request,
    x_oversight_token: Annotated[str | None, Header()] = None,
) -> str:
    """Authenticate the DPO / regulator credential.

    This is not a company API key and cannot be minted by any tenant, so a
    compromised company credential cannot escalate into cross-tenant access.
    Compared in constant time so the token cannot be reconstructed from
    response timing.
    """
    if not x_oversight_token or not hmac.compare_digest(
        x_oversight_token, settings.AUDIT_OVERSIGHT_TOKEN
    ):
        logger.warning(
            "Rejected oversight request from %s",
            request.client.host if request.client else "unknown",
        )
        raise AuthenticationError

    return x_oversight_token


def _record_oversight_access(
    audit: AuditService, request: Request, action: str, metadata: dict | None = None
) -> None:
    """Record that a privileged reader looked.

    The watchers are watched. This appends to the same hash-chained table being
    read, so an oversight user cannot examine the trail without the examination
    itself becoming part of it - and cannot then remove that entry.
    """
    audit.record(
        actor_type="system",
        action=action,
        entity_type="audit_log",
        outcome="success",
        ip_address=request.client.host if request.client else None,
        request_id=getattr(request.state, "request_id", None),
        metadata={"access_tier": "oversight", **(metadata or {})},
    )


# -----------------------------------------------------------------------------
# Company-facing
# -----------------------------------------------------------------------------


@router.get(
    "/entries",
    response_model=AuditPage,
    summary="Query this company's audit trail",
    dependencies=[Depends(require_verified_company)],
)
def query_audit_trail(
    context: Annotated[CurrentCompany, Depends(RequireScope("audit:read"))],
    service: QueryDep,
    transfer_id: UUID | None = None,
    action: Annotated[str | None, Query(max_length=64)] = None,
    outcome: Annotated[str | None, Query(max_length=16)] = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AuditPage:
    """Audit entries for this company.

    Scoped to entries stamped with this company plus entries on any transfer it
    is a party to. IP addresses and user agents are omitted: they are personal
    data, frequently the employee's own, and an employer has no lawful need for
    them.

    Paginated by keyset - pass the returned `next_cursor` as `before_seq`.
    """
    params = AuditQueryParams(
        transfer_id=transfer_id,
        action=action,
        outcome=outcome,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        before_seq=before_seq,
    )

    entries, next_cursor, has_more, scope_complete = service.query_trail(
        scope=AuditScope(company_id=context.company_id),
        params=params,
        limit=limit,
    )
    return AuditPage(
        entries=entries,
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=len(entries),
        scope_complete=scope_complete,
    )


@router.get(
    "/transfers/{transfer_id}",
    response_model=list[AuditEntryPublic],
    summary="Full audit history for one transfer",
    dependencies=[Depends(require_verified_company)],
)
def transfer_audit_trail(
    transfer_id: UUID,
    context: Annotated[CurrentCompany, Depends(RequireScope("audit:read"))],
    service: QueryDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[AuditEntryPublic]:
    """Every recorded action on one transfer.

    A transfer this company is not a party to returns 404, identical to one that
    does not exist.
    """
    return service.get_transfer_trail(
        transfer_id=transfer_id,
        scope=AuditScope(company_id=context.company_id),
        limit=limit,
    )


@router.get(
    "/consents/{consent_id}/verify",
    response_model=ConsentRecordVerification,
    summary="Verify one consent record",
    dependencies=[Depends(require_verified_company), Depends(limit_verification)],
)
def verify_consent_record(
    consent_id: UUID,
    context: Annotated[CurrentCompany, Depends(RequireScope("audit:read"))],
    service: QueryDep,
) -> ConsentRecordVerification:
    """Confirm a consent record has not been altered since it was written.

    Available to a company party to the transfer. It verifies this record's
    content and its link to the preceding record - not the whole chain, which
    would expose cross-tenant sequence data. Full-chain verification is
    available to the data protection officer.
    """
    return ConsentRecordVerification(
        **service.verify_consent_record(
            consent_id=consent_id, scope=AuditScope(company_id=context.company_id)
        )
    )


# -----------------------------------------------------------------------------
# Oversight (DPO / regulator)
# -----------------------------------------------------------------------------


@router.get(
    "/oversight/entries",
    response_model=AuditPageOversight,
    summary="Query the full audit trail (oversight)",
    dependencies=[Depends(require_oversight)],
)
def oversight_audit_trail(
    request: Request,
    service: QueryDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    company_id: UUID | None = None,
    transfer_id: UUID | None = None,
    action: Annotated[str | None, Query(max_length=64)] = None,
    outcome: Annotated[str | None, Query(max_length=16)] = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AuditPageOversight:
    """The complete trail, across all tenants.

    Note what this does and does not expose. audit_log holds identifiers, not
    people: metadata is scrubbed on write, and nothing here joins to
    employees_ref or to consent notice text. A regulator can verify how the
    system behaved without being handed the employees' personal data.

    Every call is recorded in the trail being read.
    """
    _record_oversight_access(
        audit,
        request,
        "audit.oversight_query",
        {"filtered_company": str(company_id) if company_id else None},
    )

    params = AuditQueryParams(
        transfer_id=transfer_id,
        company_id=company_id,
        action=action,
        outcome=outcome,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        before_seq=before_seq,
    )

    entries, next_cursor, has_more, scope_complete = service.query_trail(
        scope=AuditScope(oversight=True), params=params, limit=limit
    )

    return AuditPageOversight(
        entries=entries,
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=len(entries),
        scope_complete=scope_complete,
    )


@router.get(
    "/oversight/verify/chains",
    response_model=ChainVerificationResponse,
    summary="Verify both hash chains (oversight)",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_oversight), Depends(limit_verification)],
)
def verify_chains(
    request: Request,
    service: QueryDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> ChainVerificationResponse:
    """Walk both hash chains and report any break, naming the exact sequence.

    An intact result means every consent and audit record still hashes to what
    was recorded, and each links to its predecessor - so no row has been
    altered or removed since it was written.

    A break names the `seq` where the chain diverges. That is the point of the
    design: tampering is detectable even by someone holding database owner
    privileges, because they cannot recompute the chain without the original
    content.

    Returns HTTP 200 whether or not the chains are intact - a broken chain is a
    successful verification that found a problem, and callers must read
    `all_chains_intact` rather than the status code.
    """
    report = service.verify_chains()

    _record_oversight_access(
        audit,
        request,
        "audit.chain_verified",
        {
            "all_chains_intact": report["all_chains_intact"],
            "breaks_found": sum(len(c["breaks"]) for c in report["chains"]),
        },
    )

    return ChainVerificationResponse(**report)
