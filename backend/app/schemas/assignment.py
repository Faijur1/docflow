"""Request and response shapes for the claim queue."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class AssignmentPublic(BaseModel):
    """One company's claim on a transfer.

    Only ever returned to the company that holds it. The counterparty does not
    see this: who handles a request is internal staffing, and the other side
    learning which person covers which branch is a leak with no operational
    purpose.
    """

    model_config = ConfigDict(extra="forbid")

    id: UUID
    transfer_id: UUID
    claimed_by: UUID
    # Resolved within the holding company only, which is the same company that
    # is allowed to read this object.
    claimed_by_name: str | None = None
    claimed_at: datetime
    released_at: datetime | None = None


class ReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Optional, and capped to match the column. Worth having when an admin
    # takes a request off somebody: "on leave until the 20th" is the difference
    # between a record and a mystery.
    reason: Annotated[str | None, Field(default=None, max_length=200)] = None


class ReassignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    to_user_id: UUID
    reason: Annotated[str | None, Field(default=None, max_length=200)] = None
