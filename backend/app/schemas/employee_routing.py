"""Shapes for routing a former employee to a branch."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class EmployeeRoutingPublic(BaseModel):
    """A former employee, as routing needs to see them.

    Narrow, but not as narrow as it was. The stored row also carries
    email_hash, phone and phone_hash; routing needs none of those, the service
    does not read them, and this model is the second barrier rather than the
    only one.

    The address IS here, having first been left out. An admin deciding which
    branch somebody worked at needs to know which person they are looking at,
    and a name alone does not distinguish two people of the same name - while
    tagging the wrong one shows their documents to a branch that should not
    see them. It is their own former employee's address, which they already
    hold.
    """

    model_config = ConfigDict(extra="forbid")

    id: UUID
    full_name: str
    email: EmailStr
    employee_code: str | None = None
    employment_end: date | None = None
    location_id: UUID | None = None
    location_name: str | None = None


class EmployeeRoutingListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employees: list[EmployeeRoutingPublic] = Field(default_factory=list)
    total: int
    limit: int
    offset: int


class EmployeeLocationRequest(BaseModel):
    """Null clears the tag, returning the employee to the admin queue.

    Explicitly nullable rather than omitted-means-clear: a client that left
    the field out by mistake would otherwise silently unroute somebody.
    """

    model_config = ConfigDict(extra="forbid")

    location_id: UUID | None
