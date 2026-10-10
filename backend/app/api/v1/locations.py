"""A company's branches.

WHO MAY DO WHAT
---------------
Reading is open to any authenticated member of the company: the branch list is
their own employer's structure, and every screen that assigns someone to a
branch needs it.

Writing needs `locations:manage`, which only `owner` and `admin` roles carry.
An HR reassigning themselves to another branch would be reassigning which
employees' documents they can see, so the shape of the organisation is set by
the people responsible for it.

The scope is deliberately absent from DEFAULT_SCOPES, so a newly issued API
key cannot reshape the organisation until someone grants it explicitly.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.deps import (
    CurrentCompany,
    RequireScope,
    get_audit_service,
    get_db_client,
    require_verified_company,
)
from app.schemas.location import (
    LocationCreateRequest,
    LocationListResponse,
    LocationPublic,
    LocationUpdateRequest,
)
from app.services.audit_service import AuditService
from app.services.location_service import LocationService

router = APIRouter()


def get_location_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> LocationService:
    return LocationService(db, audit)


LocationDep = Annotated[LocationService, Depends(get_location_service)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get(
    "/locations",
    response_model=LocationListResponse,
    summary="This company's branches",
    dependencies=[Depends(require_verified_company)],
)
def list_locations(
    context: Annotated[CurrentCompany, Depends(RequireScope("transfers:read"))],
    service: LocationDep,
    include_archived: Annotated[bool, Query()] = False,
) -> LocationListResponse:
    """Readable by anyone who can see this company's transfers.

    Gated on `transfers:read` rather than a scope of its own: every caller who
    can see a transfer will need to know what its branch is called, and a
    branch list nobody can read makes the routing invisible.

    Archived branches are excluded unless asked for. They still exist, and a
    screen showing historical assignments needs them.
    """
    rows = service.list_locations(
        company_id=context.company_id, include_archived=include_archived
    )
    return LocationListResponse(
        locations=[LocationPublic(**row) for row in rows], total=len(rows)
    )


@router.post(
    "/locations",
    response_model=LocationPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Add a branch",
    dependencies=[Depends(require_verified_company)],
)
def create_location(
    payload: LocationCreateRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("locations:manage"))],
    service: LocationDep,
) -> LocationPublic:
    """Names are unique per company, case-insensitively.

    "Mumbai" and "mumbai" would be two branches nobody can tell apart, and
    routing would send a request to whichever the employee happened to be
    tagged with. The database refuses the second one; this returns 409.
    """
    created = service.create_location(
        company_id=context.company_id,
        name=payload.name,
        code=payload.code,
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return LocationPublic(**created)


@router.patch(
    "/locations/{location_id}",
    response_model=LocationPublic,
    summary="Rename, recode, archive or restore a branch",
    dependencies=[Depends(require_verified_company)],
)
def update_location(
    location_id: UUID,
    payload: LocationUpdateRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("locations:manage"))],
    service: LocationDep,
) -> LocationPublic:
    """PATCH rather than DELETE, because a branch is never removed.

    `company_users` and `employees_ref` reference these rows, and those
    references explain how a past transfer was handled. Archiving takes the
    branch out of the pickers and leaves the record intact; deleting would
    break the explanation.
    """
    updated = service.update_location(
        location_id=location_id,
        company_id=context.company_id,
        name=payload.name,
        code=payload.code,
        archived=payload.archived,
        actor_type=context.actor_type,
        actor_id=context.actor_id,
        request_id=_request_id(request),
    )
    return LocationPublic(**updated)
