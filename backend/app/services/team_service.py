"""Managing the people who already have an account at a company.

WHY THIS IS SEPARATE FROM UserService
-------------------------------------
UserService is about identity and authentication, is constructed as
UserService(db) in several places, and mostly does not write. Everything here
writes and therefore needs an audit trail, which is why every other writing
service in this codebase takes (db, audit).

WHAT MAKES THESE OPERATIONS CONSEQUENTIAL
-----------------------------------------
Changing somebody's branch changes which employees' documents they can see.
Disabling an account ends its access on the very next request. Neither is a
preference, so both are audited, both are scoped to the company on the write
as well as the read, and both refuse the cases that would leave a company
locked out of its own account.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from app.core.exceptions import DocFlowError, NotFoundError
from app.services.audit_service import AuditService
from app.services.user_service import company_user_public

logger = logging.getLogger(__name__)


# Never "owner". There is one, it is whoever registered the company, and
# handing it over is a different operation - the same rule invites apply.
SETTABLE_ROLES = frozenset({"admin", "member"})


class CannotChangeOwnerError(DocFlowError):
    status_code = 409
    message = "The owner's role cannot be changed here."


class RoleNotSettableError(DocFlowError):
    status_code = 422
    message = "A colleague can be an admin or a member."


class CannotChangeOwnRoleError(DocFlowError):
    """Refusing is kinder than letting an admin remove their own access to the
    page they are standing on."""

    status_code = 409
    message = "You cannot change your own role. Ask an owner to do it."


class CannotDisableSelfError(DocFlowError):
    status_code = 409
    message = "You cannot disable your own account."


class BranchNotUsableError(DocFlowError):
    status_code = 409
    message = "That branch is not available for routing."


class TeamService:
    def __init__(self, db, audit: AuditService) -> None:
        self._db = db
        self._audit = audit
        # Only for resolving a branch name on the way out.
        from app.services.user_service import UserService

        self._users = UserService(db)

    def update_company_user(
        self,
        *,
        user_id: UUID,
        company_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        acting_user_id: UUID | None,
        role: str | None = None,
        location_id: UUID | None = None,
        change_location: bool = False,
        request_id: str | None = None,
    ) -> dict:
        """Change a colleague's role, their branch, or both.

        change_location separates "set the branch to nothing" from "leave the
        branch alone". Both arrive as location_id=None, and conflating them
        would silently unroute somebody whenever an admin edited only a role.

        WHY THE OWNER CANNOT BE CHANGED HERE
        -----------------------------------
        There is one owner, it is whoever registered the company, and handing
        that over is a different operation with different consequences - the
        same reason "owner" is not an invitable role.

        WHY YOU CANNOT CHANGE YOUR OWN ROLE
        ----------------------------------
        An admin demoting themselves loses this endpoint in the same request
        and would then need an owner to undo it. Refusing is kinder than
        letting somebody lock themselves out of the page they are standing on.
        """
        target = self._get_own_user(user_id, company_id)

        if role is not None:
            if target["role"] == "owner":
                raise CannotChangeOwnerError()
            if role not in SETTABLE_ROLES:
                raise RoleNotSettableError()
            if acting_user_id is not None and str(acting_user_id) == str(user_id):
                raise CannotChangeOwnRoleError()

        changes: dict = {}
        if role is not None and role != target["role"]:
            changes["role"] = role
        if change_location:
            branch = str(location_id) if location_id else None
            if location_id is not None:
                self._assert_branch_usable(location_id, company_id)
            current = str(target["location_id"]) if target.get("location_id") else None
            if branch != current:
                changes["location_id"] = branch

        if not changes:
            # Nothing to do. Writing anyway would produce an audit entry
            # describing a change that did not happen.
            return self._public(target, company_id)

        (
            self._db.table("company_users")
            .update(changes)
            .eq("id", str(user_id))
            # Scoped on the write as well as the read: an update matching on
            # id alone is one forgotten filter from editing another company's
            # account.
            .eq("company_id", str(company_id))
            .execute()
        )

        # One entry per thing that actually changed, because a reader of the
        # log is asking "when did their branch change", not "when was this row
        # touched".
        if "role" in changes:
            self._audit.record(
                actor_type=actor_type,
                actor_id=actor_id,
                action="company_user.role_changed",
                entity_type="company_user",
                entity_id=str(user_id),
                company_id=company_id,
                request_id=request_id,
                metadata={"from": target["role"], "to": changes["role"]},
            )
        if "location_id" in changes:
            self._audit.record(
                actor_type=actor_type,
                actor_id=actor_id,
                action="company_user.branch_changed",
                entity_type="company_user",
                entity_id=str(user_id),
                company_id=company_id,
                request_id=request_id,
                # Branch ids, never the person's name or address. This changes
                # which employees' documents they can see, so it is worth
                # being able to read back precisely.
                metadata={
                    "from": (
                        str(target["location_id"])
                        if target.get("location_id")
                        else None
                    ),
                    "to": changes["location_id"],
                },
            )

        logger.info(
            "Company user %s updated at company %s: %s",
            user_id,
            company_id,
            sorted(changes),
        )
        return self._public({**target, **changes}, company_id)

    def set_company_user_disabled(
        self,
        *,
        user_id: UUID,
        company_id: UUID,
        disabled: bool,
        actor_type: str,
        actor_id: UUID | None,
        acting_user_id: UUID | None,
        reason: str | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Stop or restore someone's access.

        Takes effect on the next request, not the next sign-in:
        load_company_user re-reads the row every time and returns nothing for
        a disabled account, so an open session stops working immediately
        without touching the session cutoff.

        The owner cannot be disabled, and nobody can disable themselves - both
        would lock a company out of its own account from inside the page doing
        it.
        """
        target = self._get_own_user(user_id, company_id)

        if disabled:
            if target["role"] == "owner":
                raise CannotChangeOwnerError(
                    "The owner's account cannot be disabled."
                )
            if acting_user_id is not None and str(acting_user_id) == str(user_id):
                raise CannotDisableSelfError()

        now = datetime.now(timezone.utc).isoformat()
        if disabled:
            payload: dict = {
                "disabled_at": now,
                "disabled_reason": (reason or "").strip()[:200] or None,
            }
        else:
            payload = {
                "disabled_at": None,
                "disabled_reason": None,
                # A restored account that is still locked out would look
                # broken; the same reasoning the password reset applies.
                "failed_attempts": 0,
                "locked_until": None,
            }

        (
            self._db.table("company_users")
            .update(payload)
            .eq("id", str(user_id))
            .eq("company_id", str(company_id))
            .execute()
        )

        self._audit.record(
            actor_type=actor_type,
            actor_id=actor_id,
            action="company_user.disabled" if disabled else "company_user.enabled",
            entity_type="company_user",
            entity_id=str(user_id),
            company_id=company_id,
            request_id=request_id,
            # Whether a reason was given, not the reason itself: it is free
            # text about a person, and the audit log is read by people who do
            # not need it.
            metadata={"reason_given": bool(payload.get("disabled_reason"))},
        )

        logger.info(
            "Company user %s %s at company %s",
            user_id,
            "disabled" if disabled else "enabled",
            company_id,
        )
        return self._public({**target, **payload}, company_id)

    def _get_own_user(self, user_id: UUID, company_id: UUID) -> dict:
        rows = (
            self._db.table("company_users")
            .select(
                "id,email,full_name,role,location_id,disabled_at,"
                "email_verified_at,last_login_at"
            )
            .eq("id", str(user_id))
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            # NotFound whether they are at another company or do not exist.
            # Distinguishing them would let an admin discover who works where.
            raise NotFoundError("That colleague was not found at your company.")
        return rows[0]

    def _assert_branch_usable(self, location_id: UUID, company_id: UUID) -> None:
        """The branch must be this company's own, and still open.

        Another company's branch would scope this person to rows they may
        never see, and the mismatch would surface only as an empty queue. An
        archived one would route their work to a list nobody reads.
        """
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

    def _public(self, row: dict, company_id: UUID) -> dict:
        location_id = row.get("location_id")
        return company_user_public(
            row,
            self._users.branch_name(company_id, UUID(location_id))
            if location_id
            else None,
        )
