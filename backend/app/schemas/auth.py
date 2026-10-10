"""Request and response schemas for the auth surface.

Validation rules mirror the database CHECK constraints deliberately. The
database is the last line of defence; these schemas are the first, and they let
us reject bad input with a clear 422 instead of a constraint violation.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from app.core.hashing import normalize_email, normalize_phone
from app.core.password_policy import (
    MAX_LENGTH as PASSWORD_MAX,
    MIN_LENGTH as PASSWORD_MIN,
    describe_failure,
)

# Mirrors the database constraints in 0002_companies.sql.
_CIN_RE = re.compile(r"^[A-Z0-9]{21}$")
_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z0-9]{13}$")
_DOMAIN_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
_E164_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")

# Scopes a key may hold. An unknown scope is rejected rather than ignored, so a
# typo cannot silently produce a key with fewer permissions than intended.
ApiScope = Literal[
    "transfers:read",
    "transfers:write",
    "consents:read",
    "consents:write",
    "employees:read",
    "employees:write",
    "audit:read",
    "keys:manage",
    "locations:manage",
    "users:manage",
]

DEFAULT_SCOPES: tuple[ApiScope, ...] = (
    "transfers:read",
    "transfers:write",
    "consents:read",
    "consents:write",
    "employees:read",
    "employees:write",
)


class OwnerAccountInput(BaseModel):
    """The person registering, who becomes the company's first user.

    Without this, registration produced a company and an API key that no human
    could sign in to - the API key is for machines, and there was no account
    behind /login.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    full_name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr
    # Never echoed back, never logged, and stored only as an Argon2id digest.
    password: Annotated[str, Field(min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)]

    @field_validator("email")
    @classmethod
    def _normalize_owner_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        # Names every unmet requirement, so the caller can say what is missing
        # rather than just "invalid".
        problem = describe_failure(value)
        if problem:
            raise ValueError(problem)
        return value


class CompanyRegistrationRequest(BaseModel):
    """Public registration payload. Rate-limited and unauthenticated."""

    # Reject unexpected fields outright: silently ignoring them invites a caller
    # to think they set something (like `status`) that we never read.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    legal_name: Annotated[str, Field(min_length=2, max_length=250)]
    contact_email: EmailStr
    contact_phone: Annotated[str | None, Field(default=None, max_length=20)]

    cin: Annotated[str | None, Field(default=None)]
    pan: Annotated[str | None, Field(default=None)]
    gstin: Annotated[str | None, Field(default=None)]

    # The first user of this company, created with the 'owner' role.
    owner: OwnerAccountInput

    @model_validator(mode="after")
    def _documents_required_without_a_corporate_domain(self) -> "CompanyRegistrationRequest":
        """A registrant on a mailbox provider must show a registration number.

        There is no domain to prove control of, so the evidence has to be
        something else. GST or CIN - not both: a sole proprietorship may have
        GST and no CIN, and a dormant private limited the reverse.

        Checked here as well as by the database so the answer names the field
        and explains why, rather than surfacing as a constraint violation. This
        is not a judgement about the company: running on Gmail is ordinary for
        smaller Indian employers, which is precisely why this path exists
        instead of registration refusing them.
        """
        from app.core.email_domains import verification_path_for

        if verification_path_for(self.owner.email) != "documents":
            return self

        if not (self.gstin or self.cin):
            raise ValueError(
                "Because you are registering with a personal email provider "
                "rather than your company's own domain, we need a GSTIN or CIN "
                "so your company can be verified."
            )
        return self

    @field_validator("contact_email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("contact_phone")
    @classmethod
    def _validate_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = normalize_phone(value)
        if not _E164_RE.match(normalized):
            raise ValueError("Phone must be in E.164 format, e.g. +919876543210")
        return normalized

    @field_validator("cin", "pan", "gstin")
    @classmethod
    def _uppercase_identifiers(cls, value: str | None) -> str | None:
        return value.upper() if value else None

    @field_validator("cin")
    @classmethod
    def _validate_cin(cls, value: str | None) -> str | None:
        if value and not _CIN_RE.match(value):
            raise ValueError("CIN must be 21 uppercase alphanumeric characters")
        return value

    @field_validator("pan")
    @classmethod
    def _validate_pan(cls, value: str | None) -> str | None:
        if value and not _PAN_RE.match(value):
            raise ValueError("PAN must match the format AAAAA9999A")
        return value

    @field_validator("gstin")
    @classmethod
    def _validate_gstin(cls, value: str | None) -> str | None:
        if value and not _GSTIN_RE.match(value):
            raise ValueError("GSTIN must be 15 characters, starting with 2 digits")
        return value



class CompanyPublic(BaseModel):
    """Company data safe to return to its own authenticated caller."""

    id: UUID
    legal_name: str
    contact_email: str
    status: str
    verified_at: datetime | None = None
    created_at: datetime


class ApiKeyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Annotated[str, Field(min_length=1, max_length=100)]
    scopes: Annotated[list[ApiScope], Field(default_factory=lambda: list(DEFAULT_SCOPES))]
    # Optional lifetime. Short-lived keys are strongly preferred for integrations.
    expires_in_days: Annotated[int | None, Field(default=None, ge=1, le=730)]

    @field_validator("scopes")
    @classmethod
    def _dedupe_scopes(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("At least one scope is required")
        return sorted(set(value))


class ApiKeyPublic(BaseModel):
    """API key metadata. Deliberately contains no hash and no secret."""

    id: UUID
    name: str
    key_prefix: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None


class ApiKeyIssuedResponse(BaseModel):
    """Returned once, at creation. The plaintext key is never retrievable again."""

    key: ApiKeyPublic
    # The only time this value exists outside the caller's own storage.
    plaintext_key: str
    warning: str = (
        "Store this key securely now. It cannot be retrieved again, "
        "and it will not authenticate until the company is verified."
    )


class RegisteredOwner(BaseModel):
    """The account created alongside the company. Carries no password."""

    id: UUID
    email: str
    full_name: str
    role: str


class RegistrationResponse(BaseModel):
    company: CompanyPublic
    initial_key: ApiKeyIssuedResponse
    owner: RegisteredOwner


class AuthContextResponse(BaseModel):
    """Describes the credential the current request authenticated with."""

    company: CompanyPublic
    scopes: list[str]
    # 'api_client' or 'company_user'.
    actor_type: str = "api_client"
    # Set only when authenticated with an API key.
    api_key_id: UUID | None = None
    # Set only when authenticated with a session.
    user_id: UUID | None = None
    user_email: str | None = None
    role: str | None = None
