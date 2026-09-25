"""Request and response shapes for a company's branches."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LocationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    # Optional short form for companies that already have branch codes.
    code: str | None = Field(default=None, max_length=32)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        # str_strip_whitespace has already run, so a name of spaces arrives
        # empty. The database refuses it too; saying so here gives a usable
        # message instead of a constraint violation.
        if not value:
            raise ValueError("A branch needs a name.")
        return value

    @field_validator("code")
    @classmethod
    def _blank_code_is_none(cls, value: str | None) -> str | None:
        return value or None


class LocationUpdateRequest(BaseModel):
    """Every field optional: this is a partial update.

    `None` means "leave alone" rather than "clear", which is why clearing a
    code is done by sending an empty string. Without that distinction there is
    no way to express "do not touch the code" and "remove the code" in the
    same shape.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=120)
    code: str | None = Field(default=None, max_length=32)
    # True archives, False restores, None leaves it as it is.
    archived: bool | None = None


class LocationPublic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    name: str
    code: str | None = None
    # Set when retired from pickers. The branch is never deleted, because
    # company_users and employees_ref reference it and those references
    # describe how past transfers were handled.
    archived_at: datetime | None = None
    created_at: datetime


class LocationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locations: list[LocationPublic] = Field(default_factory=list)
    total: int
