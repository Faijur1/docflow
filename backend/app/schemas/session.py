"""Sign-in request and response shapes.

The session token appears in NONE of these. It travels only as an HttpOnly
cookie, so nothing here can leak it into a response body a script could read.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.hashing import normalize_email


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    # Bounded so a very long input cannot be used to make hashing expensive.
    password: Annotated[str, Field(min_length=1, max_length=256)]

    @field_validator("email")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_email(value)


class SessionUser(BaseModel):
    id: UUID | None = None
    email: str
    full_name: str
    role: str
    # The branch, so the portal can label the shell and - more importantly -
    # explain a short list. A member assigned to a branch sees only that
    # branch's releases, and an interface that showed an unexplained empty
    # table would read as a broken product.
    location_id: UUID | None = None
    location_name: str | None = None


class SessionResponse(BaseModel):
    """What the portal needs to render a signed-in shell.

    company_status is included deliberately: the portal must be able to show a
    pending company why it cannot do anything yet.
    """

    user: SessionUser | None = None
    company_id: UUID
    company_name: str
    company_status: str
    expires_at: datetime | None = None


class CompanyUserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr
    full_name: Annotated[str, Field(min_length=1, max_length=200)]
    # Length over composition rules: character classes push people towards
    # predictable substitutions, while length is what actually costs an attacker.
    password: Annotated[str, Field(min_length=12, max_length=256)]
    role: Annotated[str, Field(pattern=r"^(owner|admin|member)$")] = "member"

    @field_validator("email")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_email(value)


class CompanyUserPublic(BaseModel):
    """A colleague, as an admin managing the company needs to see them.

    No password hash, no lockout counters, no session cutoff. The service
    projects those away before this model is ever constructed, so this is the
    second barrier rather than the only one.
    """

    model_config = ConfigDict(extra="forbid")

    id: UUID
    email: str
    full_name: str
    role: str
    location_id: UUID | None = None
    location_name: str | None = None
    disabled: bool = False
    email_verified: bool = False
    last_login_at: datetime | None = None


class CompanyUserListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    users: list[CompanyUserPublic] = Field(default_factory=list)


class CompanyUserUpdateRequest(BaseModel):
    """Change a colleague's role, their branch, or both.

    BOTH FIELDS ARE OPTIONAL, AND location_id IS AMBIGUOUS ON ITS OWN
    -----------------------------------------------------------------
    "leave the branch alone" and "set the branch to nothing" both arrive here
    as location_id=None. The route distinguishes them with
    model_fields_set, because conflating them would silently unroute somebody
    every time an admin edited only their role - and an unrouted member sees
    an empty queue with no explanation.
    """

    model_config = ConfigDict(extra="forbid")

    # Never "owner": there is one, and handing it over is a different
    # operation with different consequences.
    role: Literal["admin", "member"] | None = None
    location_id: UUID | None = None


class CompanyUserDisabledRequest(BaseModel):
    """Stop or restore someone's access.

    disabled is required rather than defaulted: a request that omitted it
    would otherwise pick a side, and the two sides are "this person keeps
    working" and "this person stops now".
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    disabled: bool
    # Free text about a person, so it is stored but never put in the audit
    # metadata - only whether one was given.
    reason: Annotated[str | None, Field(default=None, max_length=200)] = None
