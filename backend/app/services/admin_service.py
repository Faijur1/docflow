"""Platform administration: reviewing and deciding on company registrations.

WHAT THIS SERVICE IS FOR
------------------------
Verifying a company is the single most privileged action in the system. It is
what allows a company to receive other people's employment documents at all -
the gate that every other control assumes is holding.

So three properties are non-negotiable here, and each is enforced rather than
documented:

  1. Every decision is recorded in company_verification_decisions with the
     admin who made it. That table is append-only, so a decision cannot later
     be edited or quietly removed.
  2. A rejection or suspension carries a written reason. The database refuses
     the row without one - "we said no" that cannot be explained is not
     reviewable and the company cannot act on it.
  3. Every decision is also written to the audit chain, so it is part of the
     same tamper-evident record as consents and transfers.

The decision record and the audit entry are deliberately both written. The
first is the reviewable business record; the second binds it into the hash
chain.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from supabase import Client

from app.core.exceptions import DocFlowError, NotFoundError
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)

# Which status changes an admin may make, and what each is called in the
# decision record. Encoded rather than inferred, so an unexpected transition is
# a refusal rather than an accident.
_DECISIONS: dict[str, tuple[str, set[str]]] = {
    # decision -> (resulting status, statuses it may be applied from)
    "approved": ("verified", {"pending_verification", "suspended"}),
    "rejected": ("deactivated", {"pending_verification"}),
    "suspended": ("suspended", {"verified"}),
    "reinstated": ("verified", {"suspended"}),
}


class InvalidDecisionError(DocFlowError):
    status_code = 409
    message = "That decision cannot be applied to this company."


class ReasonRequiredError(DocFlowError):
    status_code = 422
    message = "A written reason is required when refusing or suspending a company."


class AdminService:
    def __init__(self, db: Client, audit: AuditService) -> None:
        self._db = db
        self._audit = audit

    # =========================================================================
    # Review queue
    # =========================================================================

    def list_companies(
        self, *, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict], int]:
        """Companies awaiting or having had a decision.

        Returns the registration identifiers an admin needs in order to check a
        company against public records - this is the one place they are exposed,
        and only to a platform admin.
        """
        query = self._db.table("companies").select(
            "id,legal_name,cin,pan,gstin,contact_email,contact_phone,"
            "verified_domain,claimed_domain,domain_verified_at,status,status_reason,"
            "verified_at,created_at",
            count="exact",
        )
        if status:
            query = query.eq("status", status)

        result = (
            query.order("created_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
        total = getattr(result, "count", None)
        if total is None:
            total = len(result.data) + offset
        return result.data, total

    def get_company(self, company_id: UUID) -> dict:
        rows = (
            self._db.table("companies")
            .select("*")
            .eq("id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Company not found.")

        company = rows[0]
        # Credential material must not travel with a review payload.
        company.pop("hr_system_webhook_url", None)
        company["decisions"] = self.decision_history(company_id)
        return company

    def decision_history(self, company_id: UUID) -> list[dict]:
        return (
            self._db.table("company_verification_decisions")
            .select("id,decision,reason,evidence,decided_at,admin_id")
            .eq("company_id", str(company_id))
            .order("decided_at", desc=True)
            .execute()
        ).data

    # =========================================================================
    # Deciding
    # =========================================================================

    def decide(
        self,
        *,
        company_id: UUID,
        admin_id: UUID,
        decision: str,
        reason: str | None = None,
        evidence: dict | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Approve, reject, suspend or reinstate a company.

        The status change and the decision record are written together. If the
        decision record fails, the status change is rolled back - a company must
        never end up verified with no record of who verified it.
        """
        if decision not in _DECISIONS:
            raise InvalidDecisionError(f"Unknown decision: {decision}")

        target_status, allowed_from = _DECISIONS[decision]

        if decision in ("rejected", "suspended"):
            if not reason or len(reason.strip()) < 10:
                # The database enforces this too; refusing here gives the admin
                # a usable message instead of a constraint violation.
                raise ReasonRequiredError

        company = self.get_company(company_id)
        current = company["status"]

        if current not in allowed_from:
            raise InvalidDecisionError(
                f"A company that is '{current}' cannot be {decision}."
            )

        previous_verified_at = company.get("verified_at")
        now = datetime.now(timezone.utc).isoformat()

        # companies_verified_consistency ties status='verified' to verified_at,
        # so the two must move together.
        update: dict = {"status": target_status, "status_reason": reason}
        update["verified_at"] = now if target_status == "verified" else None

        self._db.table("companies").update(update).eq(
            "id", str(company_id)
        ).execute()

        try:
            record = (
                self._db.table("company_verification_decisions")
                .insert({
                    "company_id": str(company_id),
                    "admin_id": str(admin_id),
                    "decision": decision,
                    "reason": reason,
                    "evidence": evidence or {},
                })
                .execute()
            ).data[0]
        except Exception:
            # Roll the status back by hand: PostgREST gives us no transaction
            # across two requests, and an unrecorded verification is worse than
            # a failed one.
            logger.exception(
                "Decision record failed for company %s; rolling back status",
                company_id,
            )
            self._db.table("companies").update({
                "status": current,
                "status_reason": company.get("status_reason"),
                "verified_at": previous_verified_at,
            }).eq("id", str(company_id)).execute()
            raise

        self._audit.record(
            actor_type="system",
            action=f"company.{decision}",
            entity_type="company",
            entity_id=str(company_id),
            company_id=company_id,
            request_id=request_id,
            metadata={
                "decision": decision,
                "from_status": current,
                "to_status": target_status,
                "admin_id": str(admin_id),
                "reason_given": bool(reason),
            },
        )

        logger.info(
            "Company %s %s by admin %s (%s -> %s)",
            company_id,
            decision,
            admin_id,
            current,
            target_status,
        )

        return {
            "company_id": company_id,
            "decision": decision,
            "status": target_status,
            "decided_at": record["decided_at"],
            "reason": reason,
        }
