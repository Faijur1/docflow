"""Transfer endpoints.

Every endpoint here is authenticated with an API key and tenant-scoped. The
authenticated company_id is never accepted from the request - it comes from the
credential, and the service checks it against the transfer's two parties.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from starlette.background import BackgroundTask

from app.api.deps import (
    CurrentCompany,
    RateLimitByCompany,
    RequireScope,
    get_audit_service,
    get_db_client,
    require_verified_company,
)
from app.core.config import settings
from app.core.file_types import ACCEPTED_DESCRIPTION
from app.schemas.assignment import (
    AssignmentPublic,
    ReassignRequest,
    ReleaseRequest,
)
from app.schemas.consent import DocumentType
from app.schemas.transfer import (
    BatchAcceptedResponse,
    BatchConsentResponse,
    BatchPublic,
    BatchRowPublic,
    CompanyDirectoryEntry,
    DocumentUploadResponse,
    DocumentReceiptBatch,
    TransferCreateRequest,
    TransferFailRequest,
    TransferListResponse,
    TransferPublic,
    TransferStartResponse,
)
from app.services.assignment_service import AssignmentService
from app.services.audit_service import AuditService
from app.services.connectors import HRSystemConnector, get_connector
from app.api.v1.consent import ConsentDep, limit_consent_requests
from app.services.batch_manifest import ManifestError, parse_manifest
from app.services.batch_service import BatchService
from app.services.transfer_service import DocumentTooLargeError, TransferService

# NOTE ON `def` RATHER THAN `async def`
# ------------------------------------
# These handlers call the Supabase client and (for consent) an HTTP mailer, both
# of which are synchronous and block. Declared `async def`, that blocking work
# runs ON the event loop, so one slow database or email call stalls every other
# request in the process - acutely bad on a single free-tier worker.
# Declared `def`, FastAPI runs them in a threadpool and the loop stays free.
# The same applies to dependencies that authenticate, which hash with Argon2.

router = APIRouter()

# Every endpoint in this router is authenticated, so all four budgets are keyed
# by the company rather than by IP. An API client chooses its own egress address;
# the company id is the thing we actually know about the caller.
#
# Four buckets rather than one, because the endpoints differ in what abusing them
# costs. The directory lookup is the only one that answers questions about
# companies the caller has no relationship with, and it is the one that was
# walkable end to end.
limit_directory_lookup = RateLimitByCompany(
    limit=settings.RATE_LIMIT_DIRECTORY_LOOKUP_PER_HOUR,
    window_seconds=3600,
    bucket="directory_lookup",
)
limit_transfer_create = RateLimitByCompany(
    limit=settings.RATE_LIMIT_TRANSFER_CREATE_PER_HOUR,
    window_seconds=3600,
    bucket="transfer_create",
)
limit_transfer_write = RateLimitByCompany(
    limit=settings.RATE_LIMIT_TRANSFER_WRITE_PER_HOUR,
    window_seconds=3600,
    bucket="transfer_write",
)
limit_transfer_read = RateLimitByCompany(
    limit=settings.RATE_LIMIT_TRANSFER_READ_PER_HOUR,
    window_seconds=3600,
    bucket="transfer_read",
)



limit_bulk_batch = RateLimitByCompany(
    limit=settings.RATE_LIMIT_BULK_BATCH_PER_HOUR,
    window_seconds=3600,
    bucket="bulk_batch",
)


def get_transfer_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    connector: Annotated[HRSystemConnector, Depends(get_connector)],
) -> TransferService:
    return TransferService(db, audit, connector)


TransferDep = Annotated[TransferService, Depends(get_transfer_service)]


def get_assignment_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> AssignmentService:
    return AssignmentService(db, audit)


AssignmentDep = Annotated[AssignmentService, Depends(get_assignment_service)]


def get_batch_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    transfers: TransferDep,
) -> BatchService:
    return BatchService(db, audit, transfers)


BatchDep = Annotated[BatchService, Depends(get_batch_service)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


# -----------------------------------------------------------------------------
# Directory
# -----------------------------------------------------------------------------


@router.get(
    "/companies/lookup",
    response_model=list[CompanyDirectoryEntry],
    summary="Find a verified company to transfer from",
    dependencies=[Depends(limit_directory_lookup), Depends(require_verified_company)],
)
def lookup_companies(
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:read"))],
    service: TransferDep,
    domain: Annotated[str | None, Query(max_length=253)] = None,
    name: Annotated[str | None, Query(min_length=3, max_length=100)] = None,
) -> list[CompanyDirectoryEntry]:
    """Look up verified companies by domain or name prefix.

    Only verified companies appear, and only their id, legal name, and domain.
    Contact details, registration identifiers, and webhook URLs are never
    listed.
    """
    rows = service.lookup_companies(domain=domain, name=name)
    return [CompanyDirectoryEntry(**row) for row in rows]


# -----------------------------------------------------------------------------
# Transfers
# -----------------------------------------------------------------------------


@router.post(
    "",
    response_model=TransferPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create a transfer request",
    dependencies=[Depends(limit_transfer_create), Depends(require_verified_company)],
)
def create_transfer(
    payload: TransferCreateRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: TransferDep,
) -> TransferPublic:
    """Request documents from a former employer.

    The authenticated company always becomes the receiving company. The transfer
    starts in 'requested' and moves no further until the employee consents.
    """
    created = service.create_transfer(
        payload=payload,
        requesting_company_id=context.company_id,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return TransferPublic(
        **service.get_transfer(
            transfer_id=UUID(created["id"]), company_id=context.company_id
        )
    )


@router.get(
    "",
    response_model=TransferListResponse,
    summary="List this company's transfers",
    dependencies=[Depends(limit_transfer_read), Depends(require_verified_company)],
)
def list_transfers(
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:read"))],
    service: TransferDep,
    assignments: AssignmentDep,
    status_filter: Annotated[str | None, Query(alias="status", max_length=32)] = None,
    # Literal, so a value the service does not understand is refused with a
    # 422 naming the field rather than silently ignored - an ignored filter
    # shows a wider list than the reader asked for.
    assigned: Annotated[Literal["mine", "unclaimed"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TransferListResponse:
    """Transfers this company sends or receives. Never another company's."""
    rows, total = service.list_transfers(
        company_id=context.company_id,
        status=status_filter,
        assigned=assigned,
        # Who "mine" means. None for an API key, which the service refuses
        # rather than answering with an empty list.
        acting_user_id=context.user_id,
        limit=limit,
        offset=offset,
        # Only for a branch-assigned member. An API key, an owner and an admin
        # are unrestricted, each for a different reason - see
        # AuthContext.restricted_to_location.
        location_id=(
            context.location_id if context.restricted_to_location else None
        ),
    )
    # One query for the page, scoped to the authenticated company - so a row
    # carries this company's own claim and never the counterparty's.
    claims = assignments.for_transfers(
        transfer_ids=[row["id"] for row in rows],
        company_id=context.company_id,
    )
    return TransferListResponse(
        transfers=[
            TransferPublic(**row, assignment=claims.get(str(row["id"])))
            for row in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{transfer_id}",
    response_model=TransferPublic,
    summary="Get one transfer",
    dependencies=[Depends(limit_transfer_read), Depends(require_verified_company)],
)
def get_transfer(
    transfer_id: UUID,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:read"))],
    service: TransferDep,
    assignments: AssignmentDep,
) -> TransferPublic:
    """A transfer this company is a party to.

    A transfer belonging to other companies returns 404, identical to one that
    does not exist.
    """
    return TransferPublic(
        **service.get_transfer(
            transfer_id=transfer_id,
            company_id=context.company_id,
            # The same restriction as the list. Applying it to the list alone
            # would leave the direct-id route open, which is the C-1 shape.
            location_id=(
                context.location_id if context.restricted_to_location else None
            ),
        ),
        assignment=assignments.for_transfer(
            transfer_id=transfer_id, company_id=context.company_id
        ),
    )


@router.post(
    "/{transfer_id}/start",
    response_model=TransferStartResponse,
    summary="Begin releasing documents",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def start_transfer(
    transfer_id: UUID,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: TransferDep,
) -> TransferStartResponse:
    """Start the transfer. Only the RELEASING company may call this.

    Returns a short-lived delivery grant. The releasing company's HR system
    presents that grant when delivering documents directly to the receiving
    company - the platform is not a hop in that path and never sees the
    documents.
    """
    return TransferStartResponse(
        **service.start_transfer(
            transfer_id=transfer_id,
            company_id=context.company_id,
            actor_id=context.actor_id,
            request_id=_request_id(request),
        )
    )


def _read_capped(
    upload: UploadFile, *, limit: int | None = None, on_exceeded=None
) -> bytes:
    """Read an upload, refusing to buffer more than the configured ceiling.

    Read in chunks rather than with .read(): a single read of an oversized body
    puts the whole thing in memory before anything can object, which on a small
    instance is the failure the limit exists to prevent. One chunk past the
    limit is enough to decide, so that is where it stops.

    Starlette spools large uploads to a temporary file, and the file object is
    what a `def` handler can read without awaiting.
    """
    limit = settings.UPLOAD_MAX_BYTES if limit is None else limit
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = upload.file.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            # The caller says what "too large" means here. A manifest that is
            # too big is a malformed request, not an oversized document, and
            # reporting it as a 413 about a document would be misleading.
            if on_exceeded is not None:
                raise on_exceeded(limit)
            raise DocumentTooLargeError(
                f"That document exceeds the {limit} byte limit."
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/batches",
    response_model=BatchAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Create many transfer requests from a CSV manifest",
    dependencies=[Depends(limit_bulk_batch), Depends(require_verified_company)],
)
def create_batch(
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: BatchDep,
    file: Annotated[UploadFile, File(description="UTF-8 CSV manifest")],
    background: BackgroundTasks,
) -> BatchAcceptedResponse:
    """Upload a manifest of people hired and where they came from.

    202, NOT 201, AND THE DIFFERENCE IS THE POINT
    ---------------------------------------------
    The rows are persisted before this returns; the transfers are not. Creating
    fifty takes tens of seconds - measured at roughly 36 at the median round
    trip - which is too long to hold a request open and long enough that a
    platform timeout would leave rows half created. So the work is accepted
    here and done in the background, and the caller polls GET /batches/{id}.

    What IS final on return are the rows rejected at validation. An operator
    who uploaded a file with a bad address should learn that immediately rather
    than by polling, so those come back in the response.

    NO CONSENT IS REQUESTED BY THIS ENDPOINT
    ----------------------------------------
    Creating a transfer emails nobody. Consent is a separate, explicit call, so
    that a manifest uploaded by mistake is a cleanup rather than fifty
    employees who cannot be un-emailed.
    """
    raw = _read_capped(
        file,
        limit=settings.BULK_MAX_BYTES,
        on_exceeded=lambda limit: ManifestError(
            f"That manifest is larger than {limit} bytes."
        ),
    )

    # Raises ManifestError (400) for a file that is not a manifest at all;
    # per-row problems come back as errors rather than an exception.
    parsed = parse_manifest(raw, receiving_company_id=context.company_id)

    batch = service.create_or_resume(
        parsed=parsed,
        company_id=context.company_id,
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )

    # After the response is delivered, exactly as document release is. The
    # parsed rows are held in the closure rather than in the database: they
    # carry the employees' details, and the batch tables are built not to.
    background.add_task(
        service.process,
        batch=batch,
        parsed=parsed,
        company_id=context.company_id,
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )

    return BatchAcceptedResponse(
        id=batch["id"],
        status=batch["status"],
        row_count=batch["row_count"],
        accepted=len(parsed.rows),
        rejected=[
            BatchRowPublic(
                row_number=error.row_number,
                status="failed",
                error_code=error.code,
                error_detail=error.detail,
            )
            for error in parsed.errors
        ],
    )


@router.post(
    "/batches/{batch_id}/consent-requests",
    response_model=BatchConsentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask every employee on a batch for consent",
    dependencies=[Depends(limit_bulk_batch), Depends(require_verified_company)],
)
def request_batch_consents(
    batch_id: UUID,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("consents:write"))],
    service: BatchDep,
    consents: ConsentDep,
) -> BatchConsentResponse:
    """One email per employee, for every row that has not been asked yet.

    SEPARATE FROM UPLOADING, DELIBERATELY
    -------------------------------------
    This is where the irreversible outward effect happens. A wrong manifest
    that created fifty transfers is a cleanup; a wrong manifest that emailed
    fifty employees is not retractable. So an operator uploads, checks what
    they got, and then sends.

    IT SPENDS THE SAME BUDGET AS THE ORDINARY ENDPOINT
    --------------------------------------------------
    One unit per email, against the per-company consent bucket that
    POST /consent/requests uses. Giving bulk its own allowance would make it a
    way around that limit rather than a use of it, which is the H-2 harm with
    an extra step in front.

    The per-transfer budget is untouched. That one is counted durably in the
    database and protects an individual employee from repeated requests; bulk
    gives no reason to weaken it, and this endpoint cannot, because it only
    ever asks each transfer once.
    """
    limiter = limit_consent_requests.limiter
    key = f"{limit_consent_requests.bucket}:{context.company_id}"

    def reserve() -> bool:
        allowed, _retry_after = limiter.check(key)
        return allowed

    summary = service.request_consents(
        batch_id=str(batch_id),
        company_id=context.company_id,
        consents=consents,
        reserve=reserve,
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return BatchConsentResponse(**summary)


@router.get(
    "/batches/{batch_id}",
    response_model=BatchPublic,
    summary="Progress and per-row outcome of a manifest",
    dependencies=[Depends(limit_transfer_read), Depends(require_verified_company)],
)
def get_batch(
    batch_id: UUID,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:read"))],
    service: BatchDep,
) -> BatchPublic:
    """What happened to each line, for the company that uploaded it.

    A batch belonging to another company is reported as missing rather than
    forbidden, for the same reason a transfer is: a 403 would confirm it
    exists.
    """
    return BatchPublic(**service.get_batch(batch_id=batch_id, company_id=context.company_id))


@router.post(
    "/{transfer_id}/documents/{document_type}",
    response_model=DocumentUploadResponse,
    summary="Send one approved document through DocFlow",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def upload_document(
    transfer_id: UUID,
    document_type: Annotated[DocumentType, Path()],
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: TransferDep,
    file: Annotated[UploadFile, File(description=f"One {ACCEPTED_DESCRIPTION} document")],
) -> DocumentUploadResponse:
    """Hand one document to the platform, for a transfer with no delivery endpoint.

    For the releasing company only, and only for a document the employee
    actually approved. The platform holds the bytes encrypted until the
    receiving company collects them, then deletes them.

    The document type is a path parameter rather than a field in the body: it is
    what the request is ABOUT, it is validated against the consent before
    anything is read, and it cannot then disagree with the file being sent.
    """
    blob = _read_capped(file)

    result = service.store_uploaded_document(
        transfer_id=transfer_id,
        company_id=context.company_id,
        document_type=document_type,
        blob=blob,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return DocumentUploadResponse(**result)


@router.get(
    "/{transfer_id}/documents/{document_type}",
    summary="Collect one document held for this transfer",
    response_class=Response,
    dependencies=[Depends(limit_transfer_read), Depends(require_verified_company)],
)
def collect_document(
    transfer_id: UUID,
    document_type: Annotated[DocumentType, Path()],
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:read"))],
    service: TransferDep,
) -> Response:
    """Download one document the platform is holding, for the receiving company.

    THE BYTES ARE DELETED AFTER THIS RESPONDS, NOT BEFORE
    -----------------------------------------------------
    Consent notice v2.0.0 promises the employee that documents passing through
    DocFlow are deleted "as soon as {to_company} has received them", so the
    release is attached as a background task: Starlette runs it once the
    response has been handed over, never while it is still being built.

    Deleting inside the handler would destroy the document before anyone
    received it - the one ordering here that cannot be recovered from except by
    asking the releasing company to upload it again.

    The honest caveat: a task that runs after the response is dispatched is not
    the same as proof the client stored the file. A connection dropped at the
    last moment could still release the bytes. That is why the failure mode is
    re-upload rather than loss, and why this is preferred over leaving documents
    to sit until the retention cap - "within seven days" is a weaker promise
    than the one actually made.
    """
    plaintext, media_type, row = service.collect_document(
        transfer_id=transfer_id,
        company_id=context.company_id,
        document_type=document_type,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )

    return Response(
        content=plaintext,
        media_type=media_type,
        headers={
            # A filename built from the document type, never from whatever the
            # releasing company called the file: that name routinely contains
            # the employee's own name, and it is not ours to pass on.
            "Content-Disposition": (
                f'attachment; filename="{document_type}{_extension(media_type)}"'
            ),
            # This response IS the document. Nothing may keep a copy.
            "Cache-Control": "no-store",
        },
        background=BackgroundTask(
            service.release_collected_document,
            transfer_id=transfer_id,
            company_id=context.company_id,
            row=row,
            actor_id=context.actor_id,
            request_id=_request_id(request),
        ),
    )


def _extension(media_type: str) -> str:
    return {
        "application/pdf": ".pdf",
        "image/png": ".png",
        "image/jpeg": ".jpg",
    }.get(media_type, "")


@router.post(
    "/{transfer_id}/receipts",
    response_model=TransferPublic,
    summary="Report what was sent or received",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def file_receipts(
    transfer_id: UUID,
    payload: DocumentReceiptBatch,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: TransferDep,
) -> TransferPublic:
    """File per-document receipts: type, checksum, and size only.

    DO NOT send document content to this endpoint. The platform records that a
    document moved and what its checksum was; it never stores the document. The
    sending and receiving companies each file their own half, and the database
    compares the two checksums itself.
    """
    service.record_receipts(
        transfer_id=transfer_id,
        company_id=context.company_id,
        receipts=payload.receipts,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return TransferPublic(
        **service.get_transfer(transfer_id=transfer_id, company_id=context.company_id)
    )


@router.post(
    "/{transfer_id}/complete",
    response_model=TransferPublic,
    summary="Mark a transfer complete",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def complete_transfer(
    transfer_id: UUID,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: TransferDep,
) -> TransferPublic:
    """Only the releasing company may complete a transfer."""
    service.complete_transfer(
        transfer_id=transfer_id,
        company_id=context.company_id,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return TransferPublic(
        **service.get_transfer(transfer_id=transfer_id, company_id=context.company_id)
    )


@router.post(
    "/{transfer_id}/fail",
    response_model=TransferPublic,
    summary="Report a transfer failure",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def fail_transfer(
    transfer_id: UUID,
    payload: TransferFailRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: TransferDep,
) -> TransferPublic:
    """Either party may report a failure."""
    service.fail_transfer(
        transfer_id=transfer_id,
        company_id=context.company_id,
        failure_code=payload.failure_code,
        failure_detail=payload.failure_detail,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return TransferPublic(
        **service.get_transfer(transfer_id=transfer_id, company_id=context.company_id)
    )


@router.post(
    "/{transfer_id}/cancel",
    response_model=TransferPublic,
    summary="Cancel a transfer",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def cancel_transfer(
    transfer_id: UUID,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    service: TransferDep,
) -> TransferPublic:
    """Either party may cancel, but only before execution has begun."""
    service.cancel_transfer(
        transfer_id=transfer_id,
        company_id=context.company_id,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return TransferPublic(
        **service.get_transfer(transfer_id=transfer_id, company_id=context.company_id)
    )


# -----------------------------------------------------------------------------
# The claim queue
# -----------------------------------------------------------------------------
# These three change who inside the company is handling a request. They never
# touch the transfer itself: `transfers.status` is shared with the counterparty
# and guarded by triggers, and an internal work assignment is not a stage of
# the transfer.
#
# `transfers:write` is the gate rather than a new scope. Claiming is ordinary
# work for anyone who can act on transfers, and reassigning is additionally
# restricted to owner/admin inside the service, by role rather than scope -
# roles are what a session carries.


@router.post(
    "/{transfer_id}/claim",
    response_model=AssignmentPublic,
    summary="Take responsibility for a transfer",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def claim_transfer(
    transfer_id: UUID,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    assignments: AssignmentDep,
) -> AssignmentPublic:
    """Claim a transfer for the signed-in person.

    Refused for an API key: a claim records which person is handling the
    request, and a key has nobody behind it. Two people claiming at the same
    moment is resolved by the database, and the loser is told who holds it.
    """
    return AssignmentPublic(
        **assignments.claim(
            transfer_id=transfer_id,
            company_id=context.company_id,
            actor_type=context.actor_type,
            actor_id=context.actor_id,
            user_id=context.user_id,
            request_id=_request_id(request),
        )
    )


@router.post(
    "/{transfer_id}/release",
    response_model=AssignmentPublic,
    summary="Hand a transfer back to the queue",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def release_transfer(
    transfer_id: UUID,
    payload: ReleaseRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    assignments: AssignmentDep,
) -> AssignmentPublic:
    """Release your own claim, or - as an owner or admin - a colleague's.

    There is no automatic release of stale claims: freeing work that is
    genuinely in progress is worse than a queue entry that looks idle, so a
    person decides.
    """
    return AssignmentPublic(
        **assignments.release(
            transfer_id=transfer_id,
            company_id=context.company_id,
            actor_type=context.actor_type,
            actor_id=context.actor_id,
            user_id=context.user_id,
            role=context.role,
            reason=payload.reason,
            request_id=_request_id(request),
        )
    )


@router.post(
    "/{transfer_id}/reassign",
    response_model=AssignmentPublic,
    summary="Move a transfer to a named colleague",
    dependencies=[Depends(limit_transfer_write), Depends(require_verified_company)],
)
def reassign_transfer(
    transfer_id: UUID,
    payload: ReassignRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:write"))],
    assignments: AssignmentDep,
) -> AssignmentPublic:
    """Owner/admin only. Releases whoever holds it and claims it for the target
    in one operation, so the live index never sees two rows.
    """
    return AssignmentPublic(
        **assignments.reassign(
            transfer_id=transfer_id,
            company_id=context.company_id,
            to_user_id=payload.to_user_id,
            actor_type=context.actor_type,
            actor_id=context.actor_id,
            user_id=context.user_id,
            role=context.role,
            reason=payload.reason,
            request_id=_request_id(request),
        )
    )
