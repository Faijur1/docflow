"""Request and response schemas for transfers and employee references.

A note on what is absent by design: no schema here accepts a company_id for the
*requesting* side. The requesting company always comes from the authenticated
credential. A field for it would be an invitation to forget the rule.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.hashing import normalize_email, normalize_phone
from app.schemas.assignment import AssignmentPublic
from app.schemas.consent import DocumentType

_E164_RE_MESSAGE = "Phone must be in E.164 format, e.g. +919876543210"


class EmployeeReferenceInput(BaseModel):
    """Minimal identity for the employee a transfer concerns.

    This is the complete set of personal data the platform accepts. There is
    deliberately no field for Aadhaar, PAN, date of birth, address, salary, or
    anything else - the schema cannot store them, and neither can this API.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    full_name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr
    phone: Annotated[str | None, Field(default=None, max_length=20)]
    # The former employer's own payroll identifier, if the requester knows it.
    employee_code: Annotated[str | None, Field(default=None, max_length=64)]
    employment_start: date | None = None
    employment_end: date | None = None

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = normalize_phone(value)
        import re

        if not re.match(r"^\+[1-9][0-9]{7,14}$", normalized):
            raise ValueError(_E164_RE_MESSAGE)
        return normalized

    @field_validator("employment_end")
    @classmethod
    def _end_after_start(cls, value: date | None, info) -> date | None:
        start = info.data.get("employment_start")
        if value and start and value < start:
            raise ValueError("Employment end cannot precede employment start")
        return value


class TransferCreateRequest(BaseModel):
    """Create a transfer request.

    The authenticated company becomes the RECEIVING company (to_company_id).
    Only the former employer is named here, and only by id - obtained from the
    company directory lookup.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    from_company_id: UUID
    employee: EmployeeReferenceInput
    requested_documents: Annotated[
        list[DocumentType], Field(min_length=1, max_length=20)
    ]
    # Where the former employer should deliver, if this company runs a system
    # that can receive. Validated for SSRF safety before it is ever handed to a
    # connector.
    #
    # Optional, because requiring it made the platform unusable by exactly the
    # companies it is meant to serve: a receiving company with no integration
    # could not create a request at all, and so could never reach the browser
    # collection path. Absent means "we will collect the documents ourselves".
    delivery_endpoint: Annotated[str | None, Field(default=None, max_length=2000)]
    idempotency_key: Annotated[str | None, Field(default=None, min_length=8, max_length=128)]

    @field_validator("requested_documents")
    @classmethod
    def _dedupe(cls, value: list[str]) -> list[str]:
        return sorted(set(value))

    @field_validator("delivery_endpoint")
    @classmethod
    def _must_be_https(cls, value: str | None) -> str | None:
        # Full SSRF validation happens in the service (it needs DNS); this is
        # the cheap structural check that rejects obvious nonsense early.
        # Absence is a choice, not a malformed value: a company with no system
        # to deliver into collects its documents from the portal instead.
        if value is None:
            return None
        if not value.startswith("https://"):
            raise ValueError("Delivery endpoint must be an https:// URL")
        return value


class EmployeeReferencePublic(BaseModel):
    """Employee reference as returned to a company party to the transfer.

    Contact details are NOT included. A company that already knows the
    employee's email does not need us to echo it, and one that does not should
    not learn it from us.
    """

    id: UUID
    full_name: str
    employee_code: str | None = None
    employment_start: date | None = None
    employment_end: date | None = None


class TransferDocumentPublic(BaseModel):
    """A per-document receipt. Metadata only - never content.

    Extra fields are FORBIDDEN rather than ignored. The row behind this model
    carries the wrapped data key, the storage path and the nonce, and the
    default "ignore" would drop them quietly - which looks identical to being
    safe right up until someone widens the query and adds a field name that
    happens to match. Forbidding makes that mistake fail in the tests instead
    of shipping.
    """

    model_config = ConfigDict(extra="forbid")

    document_type: DocumentType
    status: str
    sender_checksum: str | None = None
    receiver_checksum: str | None = None
    sender_size_bytes: int | None = None
    sent_at: datetime | None = None
    received_at: datetime | None = None
    failure_code: str | None = None

    # What kind of file is held, from the magic-byte check at upload. Lets the
    # interface name the download before fetching it.
    media_type: str | None = None

    # When the receiving company took delivery. Visible to both parties: this
    # is the handover record, and the sender seeing it is the point.
    collected_at: datetime | None = None

    # Whether bytes are held right now, derived from an unpurged storage path.
    # The interface needs "is there something to collect"; it must never need
    # to know where the object lives.
    in_custody: bool = False


class TransferPublic(BaseModel):
    id: UUID
    from_company_id: UUID
    to_company_id: UUID
    # Without these the interface can only show a UUID for the counterparty,
    # which is unreadable. Names only - the directory exposes no more than this,
    # and a transfer payload should not become a second directory.
    from_company_name: str | None = None
    to_company_name: str | None = None
    employee: EmployeeReferencePublic | None = None
    requested_documents: list[DocumentType]
    status: str
    has_active_consent: bool = False
    consented_scope: list[DocumentType] = Field(default_factory=list)
    requested_at: datetime
    consent_requested_at: datetime | None = None
    consented_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    failure_code: str | None = None
    failure_detail: str | None = None

    # How this transfer is fulfilled: "webhook" when the receiving company has
    # an endpoint, "upload" when documents pass through DocFlow. Stated rather
    # than inferred, so an interface does not have to guess from the absence of
    # something, and never the endpoint URL itself.
    fulfilment: str | None = None

    documents: list[TransferDocumentPublic] = Field(default_factory=list)
    # This company's own claim, or null when nobody here has picked it up.
    # Never the counterparty's: who handles a request is internal staffing,
    # and the service only ever resolves it for the authenticated company.
    assignment: AssignmentPublic | None = None


class BatchRowPublic(BaseModel):
    """One manifest line's outcome.

    Carries a row number and a result, never the employee. The operator
    resolves the number against the file they uploaded, which they have and
    the platform deliberately does not.
    """

    model_config = ConfigDict(extra="forbid")

    row_number: int
    status: str
    transfer_id: UUID | None = None
    # How far the created transfer has got: awaiting consent, consented,
    # in progress. Null for a row that never became one.
    transfer_status: str | None = None
    error_code: str | None = None
    error_detail: str | None = None


class BatchPublic(BaseModel):
    """A manifest upload: counts, status, and what each line did."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    status: str
    row_count: int
    created_count: int
    failed_count: int
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    rows: list[BatchRowPublic] = Field(default_factory=list)


class BatchConsentResponse(BaseModel):
    """What one consent pass over a batch did.

    Counts, not a list of people. `deferred` is the number left because the
    company's hourly consent budget ran out mid-pass - they are untouched and
    a later call picks them up, which is why it is reported rather than
    folded into failures.
    """

    model_config = ConfigDict(extra="forbid")

    requested: int
    skipped: int
    failed: int
    deferred: int


class BatchAcceptedResponse(BaseModel):
    """Returned the moment a manifest is accepted, before it is processed.

    Processing takes tens of seconds for a full batch, so the request returns
    as soon as the rows are persisted. Rows rejected at validation are already
    final and are reported here, because an operator who uploaded a bad file
    should not have to poll to discover it.
    """

    model_config = ConfigDict(extra="forbid")

    id: UUID
    status: str
    row_count: int
    # Lines that will be attempted. Not a promise that they will succeed.
    accepted: int
    # Lines already refused, with the reason for each.
    rejected: list[BatchRowPublic] = Field(default_factory=list)


class TransferListResponse(BaseModel):
    transfers: list[TransferPublic]
    total: int
    limit: int
    offset: int


class TransferStartResponse(BaseModel):
    """Returned to the former employer when a transfer begins.

    Two shapes, told apart by `fulfilment` rather than by which fields happen to
    be null - a caller should branch on a stated fact, not infer one:

      'webhook' - the receiving company runs a system that can accept delivery.
                  A grant is minted and carried here, once. It is never returned
                  in a list, a detail view, or an audit record, and only to the
                  company that must present it.

      'upload'  - the receiving company has no endpoint, so there is nowhere for
                  a grant to authorise delivery TO. None is minted; the
                  releasing company hands the documents to the platform instead.
                  A grant issued in this case would be a capability pointing at
                  nothing, which is worse than no capability at all.
    """

    transfer_id: UUID
    status: str
    fulfilment: Literal["webhook", "upload"]
    authorised_documents: list[DocumentType]
    delivery_endpoint: str | None = None
    delivery_grant: str | None = None
    grant_expires_at: datetime | None = None


class DocumentUploadResponse(BaseModel):
    """Result of handing one document to the platform.

    Carries no storage path and no key material. Those are internal bookkeeping,
    and a company that has just uploaded a file gains nothing from being told
    where it landed - while an interface that echoed the path would make it the
    sort of value that ends up in a bug report.
    """

    transfer_id: UUID
    document_type: DocumentType
    status: str
    sender_checksum: str
    size_bytes: int
    uploaded_at: datetime
    # What remains before the transfer can complete, so the interface does not
    # have to re-fetch the whole transfer to update one screen.
    awaiting_upload: list[DocumentType]


class DocumentReceiptInput(BaseModel):
    """One party's report of a single document having moved."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_type: DocumentType
    # SHA-256 of the document as it was sent or received. The document itself
    # must never be sent to this API.
    checksum: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    size_bytes: Annotated[int, Field(gt=0, le=104857600)]

    @field_validator("checksum")
    @classmethod
    def _lowercase(cls, value: str) -> str:
        return value.lower()


class DocumentReceiptBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receipts: Annotated[list[DocumentReceiptInput], Field(min_length=1, max_length=20)]


class TransferFailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    failure_code: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")]
    failure_detail: Annotated[str | None, Field(default=None, max_length=1000)]


class CompanyDirectoryEntry(BaseModel):
    """Minimal public directory record.

    Only verified companies appear, and only these fields. Contact details,
    identifiers, and webhook URLs are not part of the directory.
    """

    id: UUID
    legal_name: str
    verified_domain: str | None = None


class TransferStatusCounts(BaseModel):
    status: Literal[
        "requested",
        "consent_pending",
        "consented",
        "in_progress",
        "completed",
        "failed",
        "cancelled",
        "expired",
    ]
    count: int
