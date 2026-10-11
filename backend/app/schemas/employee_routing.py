"""Shapes for routing a former employee to a branch."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EmployeeRoutingPublic(BaseModel):
    """A former employee, as routing needs to see them.

    Deliberately narrow. The stored row carries email, email_hash and
    phone_hash; routing needs none of those, and the service does not read
    them, so this model is the second barrier rather than the only one.
    """

    model_config = ConfigDict(extra="forbid")

    id: UUID
    full_name: str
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
