"""Telling the platform which branch a former employee worked at.

WHY THIS IS AN ADMIN JOB AND NOT PART OF THE REQUEST
----------------------------------------------------
The employee record is created by the RECEIVING company from data the new
employer typed, but it belongs to the releasing company's namespace
(source_company_id). The new employer does not know which branch of the old
employer someone worked at, and if they asserted it they would be asserting a
fact about another company's internal structure - the D-5 objection.

So the branch is stated by the company it describes, after the fact. A request
for an untagged employee is visible to owners and admins and to nobody else;
tagging the record routes every later request for that person automatically.

WHY THE WHOLE SERVICE IS OWNER/ADMIN ONLY
-----------------------------------------
Reading it is as sensitive as writing it. A branch-assigned member who could
list every former employee and their branch would have the cross-branch view
that the routing filter exists to deny - obtained from a different endpoint,
which is how C-1 happened.
"""

from __future__ import annotations

import logging
from uuid import UUID

from app.core.exceptions import DocFlowError, NotFoundError
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)


class BranchNotUsableError(DocFlowError):
    """The branch does not exist for this company, or is archived.

    Archived is refused rather than silently accepted: tagging an employee to
    a closed branch would route their request to a queue nobody reads.
    """

    status_code = 409
    message = "That branch is not available for routing."


class EmployeeRoutingService:
    def __init__(self, db, audit: AuditService) -> None:
        self._db = db
        self._audit = audit

    def list_employees(
        self,
        *,
        company_id: UUID,
        untagged_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict], int]:
        """This company's former employees, as the source company.

        Scoped by source_company_id in the query. An explicit projection, not
        select("*"): the row also carries email_hash, phone and phone_hash,
        which routing has no use for, and a response model would only drop
        them after they had already been read.

        EMAIL IS INCLUDED DELIBERATELY, HAVING ONCE BEEN EXCLUDED
        ---------------------------------------------------------
        The first version withheld it as PII minimisation. In practice an
        admin routing somebody has a name and - for one record in eight - an
        employee code, which is not enough to tell two people of the same
        name apart; and tagging the wrong one shows that person's documents to
        a branch that should not see them. The address is the key their own HR
        records use, it is their own former employee, and they already hold
        it, so withholding it bought no privacy and cost correctness.

        It still never reaches the audit trail: employee.location_set records
        the branch id and nothing about the person.
        """
        query = (
            self._db.table("employees_ref")
            .select(
                "id,full_name,email,employee_code,location_id,employment_end",
                count="exact",
            )
            .eq("source_company_id", str(company_id))
        )
        if untagged_only:
            query = query.is_("location_id", "null")

        result = (
            query.order("created_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
        rows = result.data

        names = self._branch_names(company_id)
        total = getattr(result, "count", None)
        if total is None:
            total = len(rows) + offset

        return [self._public(row, names) for row in rows], total

    def set_location(
        self,
        *,
        employee_ref_id: UUID,
        company_id: UUID,
        location_id: UUID | None,
        actor_type: str,
        actor_id: UUID | None,
        request_id: str | None = None,
    ) -> dict:
        """Tag an employee to a branch, or clear the tag.

        Clearing is allowed and returns them to the admin queue - a wrong
        branch is worse than no branch, because it routes the request away
        from whoever should see it.
        """
        employee = self._get_own_employee(employee_ref_id, company_id)

        if location_id is not None:
            self._assert_branch_usable(location_id, company_id)

        self._db.table("employees_ref").update(
            {"location_id": str(location_id) if location_id else None}
        ).eq("id", str(employee_ref_id)).eq(
            # Scoped on the write as well as the read. An update that matched
            # on id alone would be one forgotten filter away from editing
            # another company's record.
            "source_company_id",
            str(company_id),
        ).execute()

        self._audit.record(
            actor_type=actor_type,
            actor_id=actor_id,
            action=(
                "employee.location_set" if location_id else "employee.location_cleared"
            ),
            entity_type="employee_ref",
            entity_id=str(employee_ref_id),
            company_id=company_id,
            request_id=request_id,
            # The branch, not the person. The audit log is read by people who
            # do not need to know whose record this is, and the entity_id
            # already identifies it for anyone who does.
            metadata={"location_id": str(location_id) if location_id else None},
        )

        logger.info(
            "Employee %s routed to branch %s at company %s",
            employee_ref_id,
            location_id,
            company_id,
        )
        updated = {**employee, "location_id": str(location_id) if location_id else None}
        return self._public(updated, self._branch_names(company_id))

    # =========================================================================
    # Internals
    # =========================================================================

    def _get_own_employee(self, employee_ref_id: UUID, company_id: UUID) -> dict:
        rows = (
            self._db.table("employees_ref")
            .select("id,full_name,email,employee_code,location_id,employment_end")
            .eq("id", str(employee_ref_id))
            .eq("source_company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            # NotFound whether it belongs to another company or does not
            # exist: distinguishing them would confirm that a given person is
            # somebody else's former employee.
            raise NotFoundError("Employee not found.")
        return rows[0]

    def _assert_branch_usable(self, location_id: UUID, company_id: UUID) -> None:
        rows = (
            self._db.table("company_locations")
            .select("id,archived_at")
            .eq("id", str(location_id))
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows or rows[0].get("archived_at"):
            raise BranchNotUsableError()

    def _branch_names(self, company_id: UUID) -> dict[str, str]:
        rows = (
            self._db.table("company_locations")
            .select("id,name")
            .eq("company_id", str(company_id))
            .execute()
        ).data
        return {str(r["id"]): r["name"] for r in rows}

    @staticmethod
    def _public(row: dict, branch_names: dict[str, str]) -> dict:
        location_id = row.get("location_id")
        return {
            "id": row["id"],
            "full_name": row["full_name"],
            "email": row["email"],
            "employee_code": row.get("employee_code"),
            "employment_end": row.get("employment_end"),
            "location_id": location_id,
            "location_name": branch_names.get(str(location_id)) if location_id else None,
        }
