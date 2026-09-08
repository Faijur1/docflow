"""Sign-in request and response shapes.

The session token appears in NONE of these. It travels only as an HttpOnly
cookie, so nothing here can leak it into a response body a script could read.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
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
