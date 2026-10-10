"""A company's branches.

WHY THIS IS ITS OWN SERVICE
---------------------------
Locations are the thing routing matches on. An HR is assigned one, an employee
is tagged with one, and a request reaches the people who can act on it because
those two point at the same row. Keeping the rows correct - unique per company,
case-insensitively, and never deleted while something references them - is the
whole job.

WHAT IS DELIBERATELY NOT HERE
-----------------------------
No deletion. A branch closes; the record of which branch handled a transfer
does not. Archiving removes it from pickers and leaves every reference
resolving, which is what an audit trail needs a year later.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from postgrest.exceptions import APIError

from app.core.config import settings
from app.core.exceptions import DocFlowError, NotFoundError
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)

_UNIQUE_VIOLATION = "23505"


class DuplicateLocationError(DocFlowError):
    """Two branches a person cannot tell apart are two branches that misroute.

    Raised for a name or code already in use by this company, including one
    differing only in case. The database decides, not a pre-check: two admins
    adding "Mumbai" at once would both pass a lookup and one would still lose.
    """

    status_code = 409
    message = "A branch with that name or code already exists."


class LocationLimitError(DocFlowError):
    status_code = 409
    message = "This company has reached its limit on branches."


_PUBLIC_COLUMNS = ("id", "name", "code", "archived_at", "created_at")


def _public(row: dict) -> dict:
    """The response shape, not the row.

    insert and update return every column, including company_id and the
    updated_at the trigger set. The response model forbids extras and refuses
    them - which is the schema saying "do not spread rows into me". Reads
    already use an explicit projection; writes now agree.
    """
    return {column: row.get(column) for column in _PUBLIC_COLUMNS}


class LocationService:
    def __init__(self, db, audit: AuditService) -> None:
        self._db = db
        self._audit = audit

    # =========================================================================
    # Read
    # =========================================================================

    def list_locations(
        self, *, company_id: UUID, include_archived: bool = False
    ) -> list[dict]:
        """This company's branches, newest name order.

        Scoped in the query rather than filtered afterwards, for the same
        reason every other tenant query is: a post-filter that is forgotten
        returns another company's rows, and nothing about the code says it was
        forgotten.
        """
        query = (
            self._db.table("company_locations")
            .select("id,name,code,archived_at,created_at")
            .eq("company_id", str(company_id))
        )
        if not include_archived:
            query = query.is_("archived_at", "null")

        return (query.order("name").execute()).data

    def get_location(self, *, location_id: UUID, company_id: UUID) -> dict:
        """One branch, or 404.

        A branch belonging to another company is reported missing rather than
        forbidden. A refusal that confirms it exists tells the caller something
        about a company they have no relationship with.
        """
        rows = (
            self._db.table("company_locations")
            .select("id,name,code,archived_at,created_at")
            .eq("id", str(location_id))
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data

        if not rows:
            raise NotFoundError("Branch not found.")
        return rows[0]

    # =========================================================================
    # Write
    # =========================================================================

    def create_location(
        self,
        *,
        company_id: UUID,
        name: str,
        code: str | None = None,
        actor_type: str = "company_user",
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        self._assert_below_limit(company_id)

        row = {
            "company_id": str(company_id),
            "name": name.strip(),
            "code": code.strip() if code and code.strip() else None,
        }

        try:
            created = (
                self._db.table("company_locations").insert(row).execute()
            ).data[0]
        except APIError as exc:
            if exc.code == _UNIQUE_VIOLATION:
                raise DuplicateLocationError from None
            raise

        self._audit.record(
        # Taken from the caller, never inferred. Both credential paths always
        # set actor_id - a key id or a user id - so an `if actor_id` test was
        # always true and recorded every API-key action as a person, with
        # actor_id pointing at a key. AuditService never raises, so nothing
        # objected.
            actor_type=actor_type,
            actor_id=actor_id,
            action="location.created",
            entity_type="company_location",
            entity_id=created["id"],
            company_id=company_id,
            request_id=request_id,
            # The branch name is the company's own operational data, not an
            # employee's, so it is safe here and useful in a review.
            metadata={"name": created["name"], "code": created["code"]},
        )

        logger.info("Created branch %s for company %s", created["id"], company_id)
        return _public(created)

    def update_location(
        self,
        *,
        location_id: UUID,
        company_id: UUID,
        name: str | None = None,
        code: str | None = None,
        archived: bool | None = None,
        actor_type: str = "company_user",
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Rename, recode, archive or restore. Never delete.

        Ownership is checked first so that a branch belonging to someone else
        answers 404 before anything is written, rather than the update simply
        matching no rows and reporting success over a no-op.
        """
        existing = self.get_location(location_id=location_id, company_id=company_id)

        changes: dict = {}
        if name is not None:
            changes["name"] = name.strip()
        if code is not None:
            # An empty string clears the code; None means "leave it alone".
            changes["code"] = code.strip() or None
        if archived is not None:
            changes["archived_at"] = (
                datetime.now(timezone.utc).isoformat() if archived else None
            )

        if not changes:
            return existing

        try:
            updated = (
                self._db.table("company_locations")
                .update(changes)
                .eq("id", str(location_id))
                .eq("company_id", str(company_id))
                .execute()
            ).data[0]
        except APIError as exc:
            if exc.code == _UNIQUE_VIOLATION:
                raise DuplicateLocationError from None
            raise

        action = "location.updated"
        if archived is True:
            action = "location.archived"
        elif archived is False:
            action = "location.restored"

        self._audit.record(
        # Taken from the caller, never inferred. Both credential paths always
        # set actor_id - a key id or a user id - so an `if actor_id` test was
        # always true and recorded every API-key action as a person, with
        # actor_id pointing at a key. AuditService never raises, so nothing
        # objected.
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            entity_type="company_location",
            entity_id=str(location_id),
            company_id=company_id,
            request_id=request_id,
            metadata={"changed": sorted(changes)},
        )

        logger.info("Updated branch %s (%s)", location_id, action)
        return _public(updated)

    # =========================================================================
    # Internals
    # =========================================================================

    def _assert_below_limit(self, company_id: UUID) -> None:
        """A cap, because nothing else bounds this.

        Branches are created by an authenticated admin, so this is not abuse
        control so much as a guard against a broken integration adding rows in
        a loop - which would make every picker in the product unusable, and
        cannot be undone by deleting, because deleting is not available.

        Archived branches count. They still occupy a name.
        """
        existing = (
            self._db.table("company_locations")
            .select("id")
            .eq("company_id", str(company_id))
            .execute()
        ).data

        if len(existing) >= settings.MAX_LOCATIONS_PER_COMPANY:
            logger.warning(
                "Company %s is at the branch limit (%s)",
                company_id,
                settings.MAX_LOCATIONS_PER_COMPANY,
            )
            raise LocationLimitError(
                f"A company may have at most "
                f"{settings.MAX_LOCATIONS_PER_COMPANY} branches, including "
                "archived ones. Archive one you no longer need, or ask us to "
                "raise the limit."
            )
