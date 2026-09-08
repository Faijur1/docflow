"""Request and response schemas for the consent flow.

The employee-facing responses are deliberately sparse. Whoever holds a consent
link is presumed to be the employee but has not yet proved it, so these
responses disclose only what someone must see to make an informed decision -
never a full email address, never other transfers, never internal identifiers
beyond the ones already in the link.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.hashing import normalize_email

DocumentType = Literal[
    "experience_letter",
    "relieving_letter",
    "salary_slip",
    "form_16",
    "pf_uan_details",
    "offer_letter",
]


class ConsentRequestCreate(BaseModel):
    """Company asks for an employee's consent on an existing transfer."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    transfer_id: UUID
    channel: Literal["email", "sms"] = "email"


class ConsentRequestCreated(BaseModel):
    """Confirmation returned to the requesting company.

    Contains no token: the token goes to the employee, not to the company that
    asked. A company able to read the token could grant consent on the
    employee's behalf, which would defeat the entire mechanism.
    """

    transfer_id: UUID
    consent_token_id: UUID
    # Masked, so the company can confirm the destination without the API
    # re-disclosing an address it may not hold.
    sent_to: str
    expires_at: datetime


class ConsentNoticeResponse(BaseModel):
    """What the employee sees before proving their identity."""

    transfer_id: UUID
    employee_name: str
    from_company: str
    to_company: str
    requested_documents: list[DocumentType]
    notice_text: str
    notice_version: str
    notice_language: str
    expires_at: datetime
    # Which mailbox or number an OTP would go to, masked.
    otp_destination: str
    purpose: Literal["grant", "withdrawal"]


class OtpSendResponse(BaseModel):
    sent_to: str
    expires_at: datetime
    sends_remaining: int


class ConsentDecisionRequest(BaseModel):
    """The employee's decision, confirmed with an OTP."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    otp: Annotated[str, Field(min_length=6, max_length=10)]
    decision: Literal["grant", "decline"]
    # Which documents the employee agrees to. Required when granting; must be a
    # subset of what was requested. Consent may narrow a request, never widen
    # it - checked here, again in the service, and again by a database trigger.
    scope_documents: Annotated[
        list[DocumentType] | None, Field(default=None, max_length=20)
    ] = None

    @field_validator("otp")
    @classmethod
    def _otp_is_numeric(cls, value: str) -> str:
        if not value.isdigit():
            raise ValueError("OTP must contain digits only")
        return value

    @field_validator("scope_documents")
    @classmethod
    def _dedupe_scope(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("Select at least one document, or decline instead")
        return sorted(set(value))


class ConsentRecordResponse(BaseModel):
    """Receipt of a recorded consent decision.

    record_hash is included on purpose: it gives the employee an independent
    handle on their own consent record, so they can later ask us to prove the
    record still matches what they agreed to.
    """

    consent_id: UUID
    transfer_id: UUID
    kind: Literal["grant", "withdrawal"]
    scope_documents: list[DocumentType]
    granted_at: datetime
    expires_at: datetime | None
    notice_version: str
    record_hash: str


class ConsentDeclinedResponse(BaseModel):
    transfer_id: UUID
    status: str = "declined"
    message: str = (
        "Your refusal has been recorded. No documents will be transferred."
    )


class WithdrawalRequestCreate(BaseModel):
    """Employee-initiated: start withdrawing a previously granted consent."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    transfer_id: UUID
    # Proves the requester knows the address the consent was tied to. Matched
    # against the stored blind index, never against plaintext.
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_email(value)


class ConsentStatusResponse(BaseModel):
    """Consent state for a transfer, for the companies party to it."""

    transfer_id: UUID
    has_active_consent: bool
    consent_id: UUID | None = None
    kind: Literal["grant", "withdrawal"] | None = None
    scope_documents: list[DocumentType] = Field(default_factory=list)
    granted_at: datetime | None = None
    expires_at: datetime | None = None
    withdrawn_at: datetime | None = None
