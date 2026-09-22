"""Audit trail and chain verification schemas.

TWO RESPONSE SHAPES FOR THE SAME ROW
------------------------------------
AuditEntryPublic is what a company sees. AuditEntryOversight is what the DPO or
a regulator sees, and it adds ip_address and user_agent.

That difference is the point, not an oversight. An IP address is personal data -
in this system it is frequently the *employee's* IP, captured when they granted
consent. Handing it to an employer alongside their audit trail would leak
personal data about the data principal to the very party the consent mechanism
exists to constrain. Oversight gets it because incident response genuinely
requires it; companies do not, because they have no lawful need for it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

AuditOutcome = Literal["success", "failure", "denied"]


class AuditEntryPublic(BaseModel):
    """One audit entry as shown to a company.

    Deliberately omits ip_address and user_agent - see the module docstring.
    """

    seq: int
    id: UUID
    action: str
    entity_type: str
    entity_id: UUID | None = None
    transfer_id: UUID | None = None
    actor_type: str
    actor_id: UUID | None = None
    company_id: UUID | None = None
    outcome: AuditOutcome
    occurred_at: datetime
    metadata: dict = Field(default_factory=dict)
    # Included so a company can independently pin an entry it has seen.
    record_hash: str


class AuditEntryOversight(AuditEntryPublic):
    """One audit entry as shown to the DPO or a regulator."""

    ip_address: str | None = None
    user_agent: str | None = None
    request_id: UUID | None = None


class AuditPage(BaseModel):
    """A keyset-paginated page of the trail.

    Keyset rather than offset: audit_log.seq is monotonic and the table is
    append-only, so a cursor on it cannot drift or skip rows the way an offset
    can when rows are appended mid-pagination.
    """

    entries: list[AuditEntryPublic]
    # Pass as `before_seq` to fetch the next (older) page. Null when exhausted.
    next_cursor: int | None = None
    has_more: bool = False
    page_size: int

    # False when this company has more transfers than the scope cap and the
    # oldest were excluded. Distinct from has_more, which is about paging
    # through a complete result: this says the result itself is incomplete.
    #
    # Stated because an audit trail that quietly omits entries is worse than
    # one that refuses. A reader cannot tell a transfer with no history from
    # one that fell outside the scope, and both look like an empty page.
    scope_complete: bool = True


class AuditPageOversight(AuditPage):
    entries: list[AuditEntryOversight]


class AuditQueryParams(BaseModel):
    """Validated filters for a trail query.

    Bounds are enforced here so an abusive query is rejected before it reaches
    the database rather than being trimmed afterwards.
    """

    model_config = ConfigDict(extra="forbid")

    transfer_id: UUID | None = None
    # Oversight only: narrow to one tenant. Applied inside the query, never as a
    # post-filter on an already-paginated page - doing that produced empty pages
    # with a non-null cursor and a page_size that did not match what was asked
    # for.
    company_id: UUID | None = None
    # Dotted verb, e.g. 'consent.granted'. Matched exactly, never as a pattern:
    # a caller-supplied LIKE pattern is a cheap way to force a table scan.
    action: Annotated[str | None, Field(default=None, max_length=64,
                                        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")] = None
    outcome: AuditOutcome | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None
    before_seq: Annotated[int | None, Field(default=None, ge=1)] = None


class ChainBreak(BaseModel):
    """One detected break, naming exactly where it is."""

    seq: int
    record_id: UUID | None = None
    problem: str


class ChainReport(BaseModel):
    """Verification result for one hash chain."""

    chain: Literal["consents", "audit_log"]
    intact: bool
    # How much was actually checked. "No breaks found" over three rows is a far
    # weaker statement than over three million, so the count is never omitted.
    rows_checked: int
    first_seq: int | None = None
    last_seq: int | None = None
    breaks: list[ChainBreak] = Field(default_factory=list)


class ChainVerificationResponse(BaseModel):
    verified_at: datetime
    all_chains_intact: bool
    chains: list[ChainReport]


class ConsentRecordVerification(BaseModel):
    """Verification of a single consent record, for the company party to it."""

    consent_id: UUID
    seq: int
    # The row's own content still hashes to its stored record_hash.
    content_intact: bool
    # Its prev_hash still matches the record that precedes it.
    links_to_previous: bool
    stored_hash: str
    computed_hash: str
    # Stated plainly so the guarantee is not overread: a single-record check
    # does not prove the whole chain is unbroken.
    scope_note: str = (
        "This verifies one record's content and its link to the preceding "
        "record. It does not verify the entire chain; full-chain verification "
        "is available to the data protection officer."
    )
