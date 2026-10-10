"""Who inside a company is handling a transfer.

WHAT A CLAIM IS, AND IS NOT
---------------------------
It is one company's internal work assignment: "I am dealing with this one."
It is not a stage of the transfer. `transfers.status` is a state machine shared
by both parties and guarded by triggers; claiming must not touch it, and
nothing here does.

Each side of a transfer claims independently, and neither sees the other's
assignment. The releasing company's queue and the receiving company's queue are
different queues about the same request.

WHY THE DATABASE DECIDES WHO WON
--------------------------------
Two people clicking at the same moment is the normal case. Both would pass any
"is it claimed?" pre-check this code could write, because neither request can
see the other. So the claim is simply attempted, and
`transfer_assignments_one_live_claim` decides - the loser gets told who holds
it.

WHY A KEY CANNOT CLAIM
----------------------
`claimed_by` is NOT NULL and an API key has no person behind it. Allowing a
claim with nobody named would put a row in the queue that cannot be chased,
reassigned, or explained. The same reasoning as audit_log refusing an
unidentified non-system actor.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from postgrest.exceptions import APIError

from app.core.exceptions import DocFlowError, NotFoundError
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)

_UNIQUE_VIOLATION = "23505"

# Roles that may take a claim off somebody else. A member may release their own
# work and nobody else's.
_MAY_REASSIGN = frozenset({"owner", "admin"})

# Claiming finished work is meaningless, and a queue full of completed requests
# is a queue nobody reads. These are the states with nothing left to do.
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "expired"})


class ClaimRequiresAPersonError(DocFlowError):
    """An API key tried to claim.

    Not a permissions problem - there is simply nobody to record. A queue entry
    naming no person cannot be chased up or handed over.
    """

    status_code = 409
    message = (
        "A claim records which person is handling the request, so it must be "
        "made by a signed-in user rather than an API key."
    )


class AlreadyClaimedError(DocFlowError):
    status_code = 409
    message = "Someone at your company is already handling this request."


class NotClaimableError(DocFlowError):
    status_code = 409
    message = "This request is finished, so there is nothing to pick up."


class NotClaimedError(DocFlowError):
    status_code = 409
    message = "Nobody at your company is currently handling this request."


class NotYoursToReleaseError(DocFlowError):
    """A member tried to release somebody else's claim.

    403 rather than 404: the caller is a colleague of the holder and already
    knows the claim exists, so there is nothing to conceal.
    """

    status_code = 403
    message = (
        "This request is being handled by a colleague. An owner or admin can "
        "reassign it."
    )


class AssigneeNotFoundError(DocFlowError):
    status_code = 404
    message = "That colleague was not found at your company."


class AssignmentService:
    def __init__(self, db, audit: AuditService) -> None:
        self._db = db
        self._audit = audit

    # =========================================================================
    # Claiming
    # =========================================================================

    def claim(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        user_id: UUID | None,
        request_id: str | None = None,
    ) -> dict:
        """Take responsibility for a transfer, if nobody else has.

        company_id is the authenticated company and is never caller-supplied -
        the same discipline that makes the authenticated company always
        to_company_id when a transfer is created. There is no code path by
        which a caller can claim into another company's queue.
        """
        if user_id is None:
            raise ClaimRequiresAPersonError()

        transfer = self._get_transfer_as_party(transfer_id, company_id)

        if transfer["status"] in _TERMINAL_STATUSES:
            raise NotClaimableError()

        try:
            created = (
                self._db.table("transfer_assignments")
                .insert(
                    {
                        "transfer_id": str(transfer_id),
                        "company_id": str(company_id),
                        "claimed_by": str(user_id),
                    }
                )
                .execute()
            ).data[0]
        except APIError as exc:
            if exc.code == _UNIQUE_VIOLATION:
                # Somebody won the race. Name them, because "already claimed"
                # without a name leaves the loser with nobody to ask.
                raise AlreadyClaimedError(self._already_claimed_message(
                    transfer_id, company_id
                )) from None
            raise

        self._audit.record(
            # From the caller, never inferred. actor_type and actor_id must
            # describe the same credential or the audit row is a lie - and
            # AuditService never raises, so a wrong pair is lost silently.
            actor_type=actor_type,
            actor_id=actor_id,
            action="transfer.claimed",
            entity_type="transfer_assignment",
            entity_id=created["id"],
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
        )

        logger.info(
            "Transfer %s claimed by user %s at company %s",
            transfer_id,
            user_id,
            company_id,
        )
        names = self._names_for({str(user_id)}, company_id)
        return self._public(created, holder_name=names.get(str(user_id)))

    # =========================================================================
    # Releasing
    # =========================================================================

    def release(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        user_id: UUID | None,
        role: str | None,
        reason: str | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Hand a transfer back to the queue.

        A member may release their own claim. Taking one off a colleague is an
        owner/admin action, which is how a claim held by somebody on leave gets
        freed - there is deliberately no automatic sweep, because releasing
        work that is genuinely in progress is worse than a stale queue entry.
        """
        live = self._get_live(transfer_id, company_id)

        own = user_id is not None and str(user_id) == str(live["claimed_by"])
        if not own and (role or "") not in _MAY_REASSIGN:
            raise NotYoursToReleaseError()

        updated = self._end_claim(
            live,
            released_by=user_id,
            reason=reason,
        )

        self._audit.record(
            actor_type=actor_type,
            actor_id=actor_id,
            action="transfer.released",
            entity_type="transfer_assignment",
            entity_id=live["id"],
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
            # Whether this was a hand-back or a takeover is the part that gets
            # asked about later.
            metadata={"own_claim": own},
        )

        logger.info(
            "Transfer %s released at company %s (own_claim=%s)",
            transfer_id,
            company_id,
            own,
        )
        return self._public(updated)

    # =========================================================================
    # Reassigning
    # =========================================================================

    def reassign(
        self,
        *,
        transfer_id: UUID,
        company_id: UUID,
        to_user_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        user_id: UUID | None,
        role: str | None,
        reason: str | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Move a transfer from whoever holds it to a named colleague.

        One operation rather than release-then-claim by the caller, so the live
        index never sees two rows and no third party can slip in between.
        Owner/admin only.
        """
        if (role or "") not in _MAY_REASSIGN:
            raise NotYoursToReleaseError(
                "Only an owner or admin can reassign a request."
            )

        transfer = self._get_transfer_as_party(transfer_id, company_id)
        if transfer["status"] in _TERMINAL_STATUSES:
            raise NotClaimableError()

        # The target must be a live colleague. The composite foreign key would
        # also refuse a stranger, but as a constraint violation rather than a
        # message naming the problem.
        assignee = self._get_colleague(to_user_id, company_id)

        live = self._get_live(transfer_id, company_id, required=False)
        if live is not None:
            if str(live["claimed_by"]) == str(to_user_id):
                # Already where it is being sent. Doing nothing is the honest
                # outcome; churning the row would invent a release that did not
                # happen.
                return self._public(live)
            self._end_claim(live, released_by=user_id, reason=reason)

        try:
            created = (
                self._db.table("transfer_assignments")
                .insert(
                    {
                        "transfer_id": str(transfer_id),
                        "company_id": str(company_id),
                        "claimed_by": str(to_user_id),
                    }
                )
                .execute()
            ).data[0]
        except APIError as exc:
            if exc.code == _UNIQUE_VIOLATION:
                raise AlreadyClaimedError(self._already_claimed_message(
                    transfer_id, company_id
                )) from None
            raise

        self._audit.record(
            actor_type=actor_type,
            actor_id=actor_id,
            action="transfer.reassigned",
            entity_type="transfer_assignment",
            entity_id=created["id"],
            company_id=company_id,
            transfer_id=transfer_id,
            request_id=request_id,
            # Ids, not names: the audit log is read by people who do not need
            # to know who works where.
            metadata={"to_user_id": str(to_user_id)},
        )

        logger.info(
            "Transfer %s reassigned to user %s at company %s",
            transfer_id,
            to_user_id,
            company_id,
        )
        return self._public(created, holder_name=assignee.get("full_name"))

    # =========================================================================
    # Reading
    # =========================================================================

    def for_transfer(self, *, transfer_id: UUID, company_id: UUID) -> dict | None:
        """This company's live claim on one transfer, if any.

        Scoped to company_id, which is what keeps a claim invisible to the
        counterparty: a claim is internal staffing, and the other side learning
        who works which branch is a leak with no operational purpose.
        """
        live = self._get_live(transfer_id, company_id, required=False)
        if live is None:
            return None
        names = self._names_for({str(live["claimed_by"])}, company_id)
        return self._public(live, holder_name=names.get(str(live["claimed_by"])))

    def for_transfers(
        self, *, transfer_ids: list[UUID], company_id: UUID
    ) -> dict[str, dict]:
        """Live claims for a page of transfers, keyed by transfer id.

        One query for the page rather than one per row.
        """
        if not transfer_ids:
            return {}

        rows = (
            self._db.table("transfer_assignments")
            .select("id,transfer_id,claimed_by,claimed_at")
            .eq("company_id", str(company_id))
            .in_("transfer_id", [str(t) for t in transfer_ids])
            .is_("released_at", "null")
            .execute()
        ).data

        names = self._names_for({r["claimed_by"] for r in rows}, company_id)
        return {
            str(row["transfer_id"]): self._public(
                row, holder_name=names.get(str(row["claimed_by"]))
            )
            for row in rows
        }

    # =========================================================================
    # Internals
    # =========================================================================

    def _end_claim(
        self, live: dict, *, released_by: UUID | None, reason: str | None
    ) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        payload: dict = {"released_at": now}
        if released_by is not None:
            payload["released_by"] = str(released_by)
        if reason:
            payload["release_reason"] = reason.strip()[:200]

        updated = (
            self._db.table("transfer_assignments")
            .update(payload)
            .eq("id", live["id"])
            .execute()
        ).data
        return updated[0] if updated else {**live, **payload}

    def _get_live(
        self, transfer_id: UUID, company_id: UUID, *, required: bool = True
    ) -> dict | None:
        rows = (
            self._db.table("transfer_assignments")
            .select("*")
            .eq("transfer_id", str(transfer_id))
            .eq("company_id", str(company_id))
            .is_("released_at", "null")
            .limit(1)
            .execute()
        ).data
        if not rows:
            if required:
                raise NotClaimedError()
            return None
        return rows[0]

    def _get_transfer_as_party(self, transfer_id: UUID, company_id: UUID) -> dict:
        """Fetch a transfer, or raise NotFound if the caller is not a party.

        Same semantics as TransferService._get_transfer_as_party, and the same
        reason for NotFound over Forbidden: a 403 would confirm the transfer
        exists, which leaks the existence of another company's business.
        """
        rows = (
            self._db.table("transfers")
            .select("id,from_company_id,to_company_id,status")
            .eq("id", str(transfer_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Transfer not found.")

        transfer = rows[0]
        if str(company_id) not in (
            transfer["from_company_id"],
            transfer["to_company_id"],
        ):
            logger.warning(
                "Company %s attempted to claim transfer %s it is not party to",
                company_id,
                transfer_id,
            )
            raise NotFoundError("Transfer not found.")
        return transfer

    def _get_colleague(self, user_id: UUID, company_id: UUID) -> dict:
        rows = (
            self._db.table("company_users")
            .select("id,full_name,disabled_at")
            .eq("id", str(user_id))
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            # Deliberately the same error whether they are at another company
            # or do not exist. An admin probing ids should not learn which.
            raise AssigneeNotFoundError()

        colleague = rows[0]
        if colleague.get("disabled_at"):
            # company_users records this as disabled_at, not a status column.
            raise AssigneeNotFoundError(
                "That colleague's account is disabled, so they cannot be "
                "given new work."
            )
        return colleague

    def _names_for(self, user_ids: set[str], company_id: UUID) -> dict[str, str]:
        if not user_ids:
            return {}
        rows = (
            self._db.table("company_users")
            .select("id,full_name")
            .eq("company_id", str(company_id))
            .in_("id", list(user_ids))
            .execute()
        ).data
        return {str(r["id"]): r.get("full_name") for r in rows}

    def _already_claimed_message(self, transfer_id: UUID, company_id: UUID) -> str:
        live = self._get_live(transfer_id, company_id, required=False)
        if not live:
            # The holder released it between the failed insert and this read.
            # Rare, and not worth inventing a name for.
            return AlreadyClaimedError.message
        names = self._names_for({str(live["claimed_by"])}, company_id)
        name = names.get(str(live["claimed_by"]))
        if not name:
            return AlreadyClaimedError.message
        return f"{name} is already handling this request."

    def _public(self, row: dict, *, holder_name: str | None = None) -> dict:
        """An explicit shape, not the raw row.

        The response models use extra="forbid", which has caught a raw row
        being spread into a response three times now. Building the shape here
        means the protection does not depend on remembering.
        """
        return {
            "id": row["id"],
            "transfer_id": row["transfer_id"],
            "claimed_by": row["claimed_by"],
            "claimed_by_name": holder_name,
            "claimed_at": row.get("claimed_at"),
            "released_at": row.get("released_at"),
        }
