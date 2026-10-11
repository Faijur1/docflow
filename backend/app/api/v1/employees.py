"""Routing former employees to the branch they worked at.

OWNER/ADMIN ONLY, FOR READING AS WELL AS WRITING
------------------------------------------------
`locations:manage` gates every route here, and that scope belongs to owner and
admin alone. A branch-assigned member who could list every former employee and
their branch would hold exactly the cross-branch view that the transfer filter
exists to deny - just obtained from a different endpoint. That is the shape of
C-1, so the gate is on the whole router rather than per route.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import (
    CurrentCompany,
    RequireScope,
    get_audit_service,
    get_db_client,
    require_verified_company,
)
from app.schemas.employee_routing import (
    EmployeeLocationRequest,
    EmployeeRoutingListResponse,
    EmployeeRoutingPublic,
)
from app.services.audit_service import AuditService
from app.services.employee_routing_service import EmployeeRoutingService

router = APIRouter()


def get_employee_routing_service(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> EmployeeRoutingService:
    return EmployeeRoutingService(db, audit)


RoutingDep = Annotated[EmployeeRoutingService, Depends(get_employee_routing_service)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get(
    "",
    response_model=EmployeeRoutingListResponse,
    summary="List this company's former employees and their branches",
    dependencies=[Depends(require_verified_company)],
)
def list_employees(
    context: Annotated[CurrentCompany, Depends(RequireScope("locations:manage"))],
    service: RoutingDep,
    untagged: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> EmployeeRoutingListResponse:
    """`untagged=true` is the admin's work queue.

    An untagged employee's transfers are invisible to every branch-assigned
    member, so without this list the requests would simply sit there with
    nobody aware of them.
    """
    rows, total = service.list_employees(
        company_id=context.company_id,
        untagged_only=untagged,
        limit=limit,
        offset=offset,
    )
    return EmployeeRoutingListResponse(
        employees=[EmployeeRoutingPublic(**row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.put(
    "/{employee_ref_id}/location",
    response_model=EmployeeRoutingPublic,
    summary="Set or clear which branch a former employee worked at",
    dependencies=[Depends(require_verified_company)],
)
def set_employee_location(
    employee_ref_id: UUID,
    payload: EmployeeLocationRequest,
    request: Request,
    context: Annotated[CurrentCompany, Depends(RequireScope("locations:manage"))],
    service: RoutingDep,
) -> EmployeeRoutingPublic:
    """Tagging routes every later request for this person automatically.

    Only this company's own former employees can be tagged, and only with its
    own branches - the second of which the database also enforces, through the
    composite foreign key added in 0025.
    """
    return EmployeeRoutingPublic(
        **service.set_location(
            employee_ref_id=employee_ref_id,
            company_id=context.company_id,
            location_id=payload.location_id,
            actor_type=context.actor_type,
            actor_id=context.actor_id,
            request_id=_request_id(request),
        )
    )
