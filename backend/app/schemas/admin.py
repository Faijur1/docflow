"""Platform administration schemas.

CompanyReview exposes registration identifiers (CIN, PAN, GSTIN) that no
company-facing schema does. That is the point: an admin has to check them
against public records to verify a company. They are never returned to another
tenant, and the company directory deliberately omits them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class AdminSessionResponse(BaseModel):
    id: UUID
    email: str
    full_name: str
    expires_at: datetime | None = None


class VerificationDecision(BaseModel):
    """One past decision about a company."""

    id: UUID
    decision: str
    reason: str | None = None
    evidence: dict = Field(default_factory=dict)
    decided_at: datetime
    admin_id: UUID


class CompanyReview(BaseModel):
    """A company as an admin sees it, for verification purposes."""

    id: UUID
    legal_name: str
    cin: str | None = None
    pan: str | None = None
    gstin: str | None = None
    contact_email: str
    contact_phone: str | None = None
    # What the registrant's own address was on. A claim, and the reviewer's
    # first check: a corporate domain claimed from a free-provider address is
    # the shape this pair exists to make visible.
    claimed_domain: str | None = None
    # Set only once control is established. Null means unproven.
    verified_domain: str | None = None
    domain_verified_at: datetime | None = None
    status: str
    status_reason: str | None = None
    verified_at: datetime | None = None
    created_at: datetime
    decisions: list[VerificationDecision] = Field(default_factory=list)


class CompanyReviewPage(BaseModel):
    companies: list[CompanyReview]
    total: int
    limit: int
    offset: int


class CompanyDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["approved", "rejected", "suspended", "reinstated"]
    # Required for rejected and suspended. Enforced by the service, and again by
    # a CHECK constraint, so a decision that cannot be explained cannot be made.
    reason: Annotated[str | None, Field(default=None, max_length=1000)] = None
    # What was checked, e.g. {"cin_verified": true, "source": "MCA portal"}.
    evidence: dict = Field(default_factory=dict)


class CompanyDecisionResult(BaseModel):
    company_id: UUID
    decision: str
    status: str
    decided_at: datetime
    reason: str | None = None
