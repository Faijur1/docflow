"""Read-only audit trail queries and chain verification.

SEPARATE FROM AuditService ON PURPOSE
-------------------------------------
AuditService writes; this class only reads. Keeping them apart means a reviewer
can confirm at a glance that nothing on the query path can mutate the trail, and
a future change that adds a write here would stand out rather than blend in.

There is no .update(), .insert(), or .delete() call anywhere in this module, and
a test asserts that by driving every method against a stub that raises on any
write. The database would refuse too - audit_log and consents are append-only,
and service_role holds no DELETE privilege on either - but the code should not
be relying on that as its first line of defence.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from supabase import Client

from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.schemas.audit import AuditQueryParams

logger = logging.getLogger(__name__)

# Stripped from company-facing responses. These are personal data - often the
# employee's own IP, captured at the moment of consent - and an employer has no
# lawful need for them.
_OVERSIGHT_ONLY_FIELDS = ("ip_address", "user_agent", "request_id")


@dataclass(frozen=True, slots=True)
class AuditScope:
    """Who is asking, and therefore what they may see.

    Exactly one of company_id / oversight is meaningful: a company scope is
    filtered to that tenant, an oversight scope is not filtered at all. The
    flag is explicit rather than inferred from company_id being None, so an
    unscoped query can never happen by accident.
    """

    company_id: UUID | None = None
    oversight: bool = False

    def __post_init__(self) -> None:
        if self.oversight and self.company_id is not None:
            raise ValueError("A scope is either oversight or company, never both")
        if not self.oversight and self.company_id is None:
            raise ValueError("A non-oversight scope requires a company_id")


class AuditQueryService:
    def __init__(self, db: Client) -> None:
        self._db = db

    # =========================================================================
    # Trail queries
    # =========================================================================

    def query_trail(
        self, *, scope: AuditScope, params: AuditQueryParams, limit: int
    ) -> tuple[list[dict], int | None, bool, bool]:
        """Return (entries, next_cursor, has_more, scope_complete).

        One extra row is fetched beyond the page size to determine has_more
        without a second count query.

        `scope_complete` is False when this company has more transfers than
        AUDIT_TRANSFER_SCOPE_LIMIT and the oldest were left out of the scope.
        It is reported rather than inferred: an audit trail that quietly omits
        entries is worse than one that refuses, because the reader cannot tell
        "nothing happened" from "we did not look there".
        """
        limit = min(limit, settings.AUDIT_MAX_PAGE_SIZE)

        # Per call, not per instance: the service is constructed per request
        # today, but a truthy value carried over from an earlier query would
        # report a complete scope for an incomplete one.
        self._scope_complete = True

        # A transfer filter is a claim of access, so it is verified rather than
        # quietly ignored. Previously a company filtering by a transfer it was
        # not party to silently received its own entries instead of an answer.
        if params.transfer_id is not None and not scope.oversight:
            self._assert_transfer_party(params.transfer_id, scope.company_id)

        query = self._db.table("audit_log").select("*")
        query = self._apply_scope(query, scope, params)
        query = self._apply_filters(query, params)

        # Fetch one extra to detect a further page.
        rows = (
            query.order("seq", desc=True).limit(limit + 1).execute()
        ).data

        has_more = len(rows) > limit
        page = rows[:limit]

        # Defence in depth: assert the tenant filter actually held. If the
        # query builder ever changes behaviour, this fails loudly rather than
        # returning another company's trail.
        if not scope.oversight:
            self._assert_company_scope(page, scope.company_id)

        entries = [self._shape(row, oversight=scope.oversight) for row in page]
        next_cursor = page[-1]["seq"] if page and has_more else None
        return entries, next_cursor, has_more, self._scope_complete

    def get_transfer_trail(
        self, *, transfer_id: UUID, scope: AuditScope, limit: int
    ) -> list[dict]:
        """Full audit history for one transfer.

        A company must be a party to the transfer. A caller who is not gets
        NotFound, never Forbidden - a 403 would confirm the transfer exists.
        """
        if not scope.oversight:
            self._assert_transfer_party(transfer_id, scope.company_id)

        rows = (
            self._db.table("audit_log")
            .select("*")
            .eq("transfer_id", str(transfer_id))
            .order("seq", desc=True)
            .limit(min(limit, settings.AUDIT_MAX_PAGE_SIZE))
            .execute()
        ).data

        return [self._shape(row, oversight=scope.oversight) for row in rows]

    # =========================================================================
    # Chain verification
    # =========================================================================

    def verify_chains(self) -> dict:
        """Run both full-chain verifiers. Oversight only.

        The chains are global - one sequence across every tenant - so a report
        necessarily discloses cross-tenant sequence numbers and row counts.
        That is why this is not available to companies; they get
        verify_consent_record instead.
        """
        summary = {
            row["chain_name"]: row
            for row in self._db.rpc("chain_summary", {}).execute().data
        }

        chains = []
        for name, rpc in (
            ("consents", "verify_consent_chain"),
            ("audit_log", "verify_audit_chain"),
        ):
            breaks = self._db.rpc(rpc, {}).execute().data or []
            info = summary.get(name, {})
            id_key = "consent_id" if name == "consents" else "audit_id"

            chains.append(
                {
                    "chain": name,
                    "intact": not breaks,
                    "rows_checked": info.get("row_count", 0),
                    "first_seq": info.get("first_seq"),
                    "last_seq": info.get("last_seq"),
                    "breaks": [
                        {
                            "seq": b["seq"],
                            "record_id": b.get(id_key),
                            "problem": b["problem"],
                        }
                        for b in breaks
                    ],
                }
            )

        all_intact = all(c["intact"] for c in chains)
        if not all_intact:
            # This means a record was altered or removed. It is the loudest
            # thing this system can report.
            logger.error(
                "CHAIN INTEGRITY FAILURE: %s",
                {c["chain"]: len(c["breaks"]) for c in chains if not c["intact"]},
            )

        return {
            "verified_at": datetime.now(timezone.utc),
            "all_chains_intact": all_intact,
            "chains": chains,
        }

    def verify_consent_record(self, *, consent_id: UUID, scope: AuditScope) -> dict:
        """Verify one consent record for a company party to its transfer."""
        rows = (
            self._db.table("consents")
            .select("id,transfer_id")
            .eq("id", str(consent_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Consent record not found.")

        if not scope.oversight:
            # Party-ship is checked on the parent transfer, and a non-party is
            # told the record does not exist.
            self._assert_transfer_party(
                UUID(rows[0]["transfer_id"]), scope.company_id
            )

        result = (
            self._db.rpc("verify_consent_record", {"p_consent_id": str(consent_id)})
            .execute()
        ).data
        if not result:
            raise NotFoundError("Consent record not found.")

        record = result[0]
        if not record["content_intact"] or not record["links_to_prev"]:
            logger.error(
                "Consent record %s failed verification (content=%s, link=%s)",
                consent_id,
                record["content_intact"],
                record["links_to_prev"],
            )

        return {
            "consent_id": record["consent_id"],
            "seq": record["seq"],
            "content_intact": record["content_intact"],
            "links_to_previous": record["links_to_prev"],
            "stored_hash": record["stored_hash"],
            "computed_hash": record["computed_hash"],
        }

    # =========================================================================
    # Internals
    # =========================================================================

    def _apply_scope(self, query, scope: AuditScope, params: AuditQueryParams):
        """Restrict a query to what the caller may see."""
        if scope.oversight:
            return query

        company_id = str(scope.company_id)

        if params.transfer_id is not None:
            # Party-ship was verified in query_trail before we got here, so the
            # transfer filter alone is the correct and complete scope.
            #
            # Returned BEFORE the transfer list is fetched, not after. That
            # list is capped, and consulting it here would both cost a query
            # nobody needs and mark a complete single-transfer answer as
            # incomplete.
            return query.eq("transfer_id", str(params.transfer_id))

        # A transfer event is stamped with the receiving company, so filtering
        # on company_id alone would hide a releasing company's own transfers
        # from it. The scope is therefore "my company's entries, plus entries on
        # any transfer I am a party to".
        transfer_ids, capped = self._my_transfer_ids(scope.company_id)
        if capped:
            # Only here does the cap mean the ANSWER is incomplete.
            self._scope_complete = False

        if transfer_ids:
            clauses = ",".join(
                [f"company_id.eq.{company_id}"]
                + [f"transfer_id.eq.{tid}" for tid in transfer_ids]
            )
            return query.or_(clauses)

        return query.eq("company_id", company_id)

    def _my_transfer_ids(self, company_id: UUID) -> tuple[list[str], bool]:
        """Transfer ids this company is a party to, bounded.

        Bounded because the clause list goes into a query; beyond the cap the
        per-transfer endpoint gives complete history for any single transfer.

        Returns (ids, capped). Capped is returned rather than recorded on the
        instance because the two callers mean different things by it: when the
        list BUILDS the scope, hitting the cap means the answer is incomplete
        and the reader must be told. When it only VERIFIES a result that was
        already scoped by transfer id, the cap says nothing about completeness
        - and reporting it there would mark every single-transfer query
        incomplete, which is a false alarm in the direction that erodes trust
        in the true ones.
        """
        rows = (
            self._db.table("transfers")
            .select("id")
            .or_(
                f"from_company_id.eq.{company_id},to_company_id.eq.{company_id}"
            )
            .order("created_at", desc=True)
            .limit(settings.AUDIT_TRANSFER_SCOPE_LIMIT)
            .execute()
        ).data

        capped = len(rows) >= settings.AUDIT_TRANSFER_SCOPE_LIMIT
        if capped:
            logger.warning(
                "Audit scope for company %s hit the %s-transfer cap; the "
                "aggregate trail omits its oldest transfers. Raise "
                "AUDIT_TRANSFER_SCOPE_LIMIT or use the per-transfer endpoint, "
                "which is always complete.",
                company_id,
                settings.AUDIT_TRANSFER_SCOPE_LIMIT,
            )

        return [row["id"] for row in rows], capped

    @staticmethod
    def _apply_filters(query, params: AuditQueryParams):
        if params.company_id:
            # Oversight-only narrowing. In the query, so pagination stays
            # consistent with what is actually returned.
            query = query.eq("company_id", str(params.company_id))
        if params.action:
            query = query.eq("action", params.action)
        if params.outcome:
            query = query.eq("outcome", params.outcome)
        if params.occurred_from:
            query = query.gte("occurred_at", params.occurred_from.isoformat())
        if params.occurred_to:
            query = query.lte("occurred_at", params.occurred_to.isoformat())
        if params.before_seq:
            # Keyset cursor: strictly older than the last row of the last page.
            query = query.lt("seq", params.before_seq)
        return query

    def _assert_company_scope(self, rows: list[dict], company_id: UUID) -> None:
        """Verify every returned row is legitimately visible to this company."""
        permitted_transfers, _capped = self._my_transfer_ids(company_id)
        permitted_transfers = set(permitted_transfers)
        for row in rows:
            if row.get("company_id") == str(company_id):
                continue
            if row.get("transfer_id") in permitted_transfers:
                continue
            logger.error(
                "Audit scope failure: entry %s returned for company %s",
                row.get("id"),
                company_id,
            )
            raise NotFoundError()

    def _assert_transfer_party(self, transfer_id: UUID, company_id: UUID) -> None:
        rows = (
            self._db.table("transfers")
            .select("id,from_company_id,to_company_id")
            .eq("id", str(transfer_id))
            .limit(1)
            .execute()
        ).data
        if not rows or str(company_id) not in (
            rows[0]["from_company_id"],
            rows[0]["to_company_id"],
        ):
            logger.warning(
                "Company %s requested audit for transfer %s it is not party to",
                company_id,
                transfer_id,
            )
            raise NotFoundError("Transfer not found.")

    @staticmethod
    def _shape(row: dict, *, oversight: bool) -> dict:
        """Project a row for its audience, stripping personal data if needed."""
        shaped = dict(row)
        shaped.pop("prev_hash", None)  # meaningful only within a full-chain walk

        if not oversight:
            for field in _OVERSIGHT_ONLY_FIELDS:
                shaped.pop(field, None)

        return shaped
