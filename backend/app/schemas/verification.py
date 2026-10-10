"""Request and response shapes for company domain verification."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class DomainVerificationRequest(BaseModel):
    """One shape for both routes, since each uses one of the two fields.

    `send_to` is optional and defaults to the signed-in person's own address,
    which is already on the claimed domain - that is how the company arrived on
    this path. It exists so a registrant can send the code to a role address
    like `hr@` that colleagues can also reach.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    send_to: EmailStr | None = None
    # Digits only, at the length the generator produces, so a malformed code is
    # refused before it costs an attempt.
    otp: str | None = Field(default=None, min_length=6, max_length=10, pattern=r"^\d+$")


class DomainVerificationSent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str
    expires_in_minutes: int


class DomainVerificationResult(BaseModel):
    """What was proven, and what still has not been.

    company_status is here deliberately. Proving control of a mailbox is the
    smaller half of being verified, and a response that reported only the
    domain would let an interface tell the user they are done.
    """

    model_config = ConfigDict(extra="forbid")

    domain: str
    domain_verified: bool
    # Still 'pending_verification' until a person approves the company.
    company_status: str
