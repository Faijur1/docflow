"""Request and response shapes for invitations."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.password_policy import (
    MAX_LENGTH as PASSWORD_MAX,
    MIN_LENGTH as PASSWORD_MIN,
)


class InviteCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    # Never "owner". There is one, it is whoever registered the company, and
    # handing it over is a different operation with different consequences.
    role: Literal["admin", "member"] = "member"
    location_id: UUID | None = None

    @field_validator("full_name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("A name is needed, so they know the invitation is theirs.")
        return value


class InviteCreatedResponse(BaseModel):
    """Deliberately empty of detail.

    It carries no invitation id, no token and no indication of whether one was
    actually created - an address that already has an account produces this
    same response. Anything more would let a company probe where people work.
    """

    model_config = ConfigDict(extra="forbid")

    message: str = (
        "If that address can be invited, an invitation is on its way to it."
    )


class InvitePublic(BaseModel):
    """What the acceptance page may show someone with no account."""

    model_config = ConfigDict(extra="forbid")

    # Their own address. They already know it; showing it lets them see the
    # invitation was addressed to them rather than forwarded.
    email: EmailStr
    full_name: str
    company_name: str
    role: str
    expires_at: datetime
    # True once a password has been set and a code sent, so a reloaded page
    # resumes at the right step instead of asking for the password again.
    awaiting_code: bool = False


class InvitePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)


class OtpSentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expires_in_minutes: int


class OtpSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Digits only, at the length the generator produces. Bounded here so a
    # malformed code is refused before it costs an attempt.
    otp: str = Field(min_length=6, max_length=10, pattern=r"^\d+$")


class InviteAcceptedResponse(BaseModel):
    """What was created. No session: they sign in normally afterwards.

    Logging them in here would mean a token from an email conferring a session,
    which is a different and larger promise than "this address is yours".
    """

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    full_name: str
    role: str


class InviteSummary(BaseModel):
    """An invitation as the admin who sent it needs to see it.

    Carries no token and no code. Those are the credentials that let a holder
    create an account against this invitation, and an admin listing does not
    need them - resending is a separate action that mints a fresh one.
    """

    model_config = ConfigDict(extra="forbid")

    id: UUID
    email: EmailStr
    full_name: str
    role: str
    location_id: UUID | None = None
    location_name: str | None = None
    # pending | awaiting_code | accepted | expired | cancelled
    status: str
    expires_at: datetime
    created_at: datetime


class InviteListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invites: list[InviteSummary] = Field(default_factory=list)
