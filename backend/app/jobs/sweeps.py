"""Background sweeps: expiry, cleanup, and retention.

DESIGN RULES, ALL OF WHICH THE TESTS PIN
----------------------------------------
1. IDEMPOTENT. Every sweep selects on a precise condition and writes a change
   that removes the row from that condition. Running twice is a no-op the
   second time; running a hundred times is the same as running twice.

2. NEVER MUTATES EVIDENCE. Sweeps touch transfers, consent_tokens, and
   employees_ref only. They never update or delete a row in consents or
   audit_log - those are append-only and the database would refuse anyway, but
   a sweep must not even try.

3. FAIL CLOSED, PER ROW. One bad row must not abort a whole sweep, and it must
   not be silently skipped either. Each failure is counted, logged with an
   identifier, and reported; the run continues.

4. BOUNDED. No sweep processes more than SWEEP_BATCH_LIMIT rows in one pass. A
   sweep that suddenly matches everything should be slow and visible, not fast
   and total.

5. NO PII IN LOGS. Employee ids only - never names, addresses, or phone numbers.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID

from supabase import Client

from app.core.config import settings
from app.services.audit_service import AuditService
from app.services.document_custody import (
    REASON_EXPIRED,
    purge_document,
    retention_cutoff,
)

logger = logging.getLogger(__name__)


@dataclass
class SweepResult:
    """What one sweep did. Returned rather than only logged, so the trigger
    endpoint and the CLI can both report it."""

    name: str
    examined: int = 0
    changed: int = 0
    failed: int = 0
    # Identifiers of rows that could not be processed, for follow-up.
    failures: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "sweep": self.name,
            "examined": self.examined,
            "changed": self.changed,
            "failed": self.failed,
        }


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: str | None) -> datetime | None:
    """Parse a timestamp, returning None if it cannot be read."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _is_past(value: str | None) -> bool:
    """True if a deadline has passed.

    An unreadable timestamp returns False here - the opposite of the API's
    fail-closed reading, and deliberately so. In a request, an unreadable expiry
    should deny access. In a sweep, it must NOT cause an irreversible deletion:
    the safe direction for a destructive batch job is to leave the row alone and
    let a human look at it.
    """
    moment = _parse(value)
    return moment is not None and moment <= _now()


class SweepService:
    def __init__(self, db: Client, audit: AuditService) -> None:
        self._db = db
        self._audit = audit
        self._limit = settings.SWEEP_BATCH_LIMIT

    # =========================================================================
    # 1. Expire consent invitations nobody answered
    # =========================================================================

    def expire_consent_invitations(self) -> SweepResult:
        """consent_pending transfers past their deadline -> expired.

        Idempotent because 'expired' is terminal and no longer matches the
        status filter.
        """
        result = SweepResult("expire_consent_invitations")

        rows = (
            self._db.table("transfers")
            .select("id,consent_expires_at,to_company_id")
            .eq("status", "consent_pending")
            .limit(self._limit)
            .execute()
        ).data

        for row in rows:
            if not _is_past(row.get("consent_expires_at")):
                continue
            result.examined += 1
            try:
                self._set_status(row["id"], "expired")
                self._invalidate_tokens_for(row["id"], "transfer_expired")
                self._audit.record(
                    actor_type="system",
                    action="transfer.expired",
                    entity_type="transfer",
                    entity_id=row["id"],
                    company_id=row.get("to_company_id"),
                    transfer_id=row["id"],
                    metadata={"reason": "consent_invitation_expired"},
                )
                result.changed += 1
            except Exception:
                logger.exception("Failed to expire transfer %s", row["id"])
                result.failed += 1
                result.failures.append(row["id"])

        return result

    # =========================================================================
    # 2. Expire consents that lapsed before they were used
    # =========================================================================

    def expire_lapsed_consents(self) -> SweepResult:
        """consented transfers whose grant expired unused -> expired.

        Note what this does NOT do: it does not touch the consents row. Consent
        records are immutable evidence. The consent expiring is a fact about
        time, not a change to the record, and the transfer is what moves.
        """
        result = SweepResult("expire_lapsed_consents")

        rows = (
            self._db.table("transfers")
            .select("id,to_company_id")
            .eq("status", "consented")
            .limit(self._limit)
            .execute()
        ).data

        for row in rows:
            grant = self._get_grant(row["id"])
            # No grant at all, or one still in date: leave it alone. A missing
            # grant on a consented transfer is an anomaly for a human to look
            # at, not something a batch job should quietly resolve.
            if grant is None or not _is_past(grant.get("expires_at")):
                continue
            # A withdrawn consent is handled by the consent flow itself, which
            # already moves the transfer. Do not double-handle it.
            if self._is_withdrawn(grant["id"]):
                continue

            result.examined += 1
            try:
                self._set_status(row["id"], "expired")
                self._audit.record(
                    actor_type="system",
                    action="transfer.expired",
                    entity_type="transfer",
                    entity_id=row["id"],
                    company_id=row.get("to_company_id"),
                    transfer_id=row["id"],
                    metadata={"reason": "consent_lapsed_before_use"},
                )
                result.changed += 1
            except Exception:
                logger.exception("Failed to expire lapsed transfer %s", row["id"])
                result.failed += 1
                result.failures.append(row["id"])

        return result

    # =========================================================================
    # 3. Invalidate consent tokens past their expiry
    # =========================================================================

    def expire_consent_tokens(self) -> SweepResult:
        """Live tokens past expires_at -> invalidated.

        A token past its expiry is already refused at request time; this closes
        it in the database so the partial unique index frees up and the row
        stops appearing in live-token queries.
        """
        result = SweepResult("expire_consent_tokens")

        rows = (
            self._db.table("consent_tokens")
            .select("id,expires_at,transfer_id")
            .is_("consumed_at", "null")
            .is_("invalidated_at", "null")
            .limit(self._limit)
            .execute()
        ).data

        for row in rows:
            if not _is_past(row.get("expires_at")):
                continue
            result.examined += 1
            try:
                self._invalidate_token(row["id"], "expired")
                result.changed += 1
            except Exception:
                logger.exception("Failed to invalidate token %s", row["id"])
                result.failed += 1
                result.failures.append(row["id"])

        if result.changed:
            # One audit entry for the batch. A row per token would flood the
            # log with events nobody reads, for state changes that are already
            # implied by the token's own timestamps.
            self._audit.record(
                actor_type="system",
                action="consent_token.expired_batch",
                entity_type="consent_token",
                metadata={"count": result.changed},
            )
        return result

    # =========================================================================
    # 4. Delete settled consent tokens
    # =========================================================================

    def purge_consent_tokens(self) -> SweepResult:
        """Hard-delete tokens settled longer ago than the retention window.

        Safe to delete because consent_tokens is staging state, not evidence.
        What actually happened is recorded in consents and audit_log, both of
        which are append-only and untouched by this.
        """
        result = SweepResult("purge_consent_tokens")
        cutoff = _now() - timedelta(days=settings.CONSENT_TOKEN_RETENTION_DAYS)

        rows = (
            self._db.table("consent_tokens")
            .select("id,created_at,consumed_at,invalidated_at")
            .limit(self._limit)
            .execute()
        ).data

        for row in rows:
            settled = row.get("consumed_at") or row.get("invalidated_at")
            created = _parse(row.get("created_at"))
            # Only settled tokens, and only ones we can confirm are old enough.
            if not settled or created is None or created > cutoff:
                continue

            result.examined += 1
            try:
                self._db.table("consent_tokens").delete().eq("id", row["id"]).execute()
                result.changed += 1
            except Exception:
                logger.exception("Failed to purge consent token %s", row["id"])
                result.failed += 1
                result.failures.append(row["id"])

        if result.changed:
            self._audit.record(
                actor_type="system",
                action="consent_token.purged_batch",
                entity_type="consent_token",
                metadata={
                    "count": result.changed,
                    "retention_days": settings.CONSENT_TOKEN_RETENTION_DAYS,
                },
            )
        return result

    # =========================================================================
    # 5. Schedule employee references for erasure
    # =========================================================================

    def schedule_employee_retention(self) -> SweepResult:
        """Set purge_after on employees whose transfers have all finished.

        An employee reference exists to serve transfers. Once every transfer
        referencing it is terminal and the retention window has passed, there is
        no lawful purpose left for holding the data, which is precisely when the
        DPDP purpose-limitation principle says it should go.
        """
        result = SweepResult("schedule_employee_retention")
        terminal = {"completed", "failed", "cancelled", "expired"}

        rows = (
            self._db.table("employees_ref")
            .select("id,purge_after,redacted_at,created_at")
            .limit(self._limit)
            .execute()
        ).data

        for row in rows:
            # Already scheduled or already erased: nothing to do. This is what
            # makes the sweep idempotent.
            if row.get("purge_after") is not None or row.get("redacted_at") is not None:
                continue

            transfers = (
                self._db.table("transfers")
                .select("id,status,completed_at,updated_at,created_at")
                .eq("employee_ref_id", row["id"])
                .execute()
            ).data

            # No transfers at all means the reference was created and never
            # used. It still ages out, measured from its own creation.
            if transfers and not all(t["status"] in terminal for t in transfers):
                continue

            last_activity = self._latest_activity(transfers) or _parse(
                row.get("created_at")
            )
            if last_activity is None:
                # Cannot establish an age, so cannot justify a deletion date.
                continue

            result.examined += 1
            try:
                purge_after = last_activity + timedelta(
                    days=settings.EMPLOYEE_RETENTION_DAYS
                )
                (
                    self._db.table("employees_ref")
                    .update({"purge_after": purge_after.isoformat()})
                    .eq("id", row["id"])
                    .execute()
                )
                self._audit.record(
                    actor_type="system",
                    action="employee_ref.retention_scheduled",
                    entity_type="employee_ref",
                    entity_id=row["id"],
                    metadata={"purge_after": purge_after.isoformat()},
                )
                result.changed += 1
            except Exception:
                logger.exception("Failed to schedule retention for %s", row["id"])
                result.failed += 1
                result.failures.append(row["id"])

        return result

    # =========================================================================
    # 6. Erase employee references
    # =========================================================================

    def purge_employee_references(self) -> SweepResult:
        """Erase employee references whose purge_after has passed.

        Two outcomes, chosen per row:

          DELETE  - nothing references the row. It goes entirely.
          REDACT  - a transfer or consent still references it. Identifying
                    fields are overwritten; the row survives so the append-only
                    consent evidence keeps its foreign key and its hash chain.

        The second case is not a workaround. Destroying the record that consent
        was given would be a worse compliance failure than retaining an
        anonymised row, and DPDP s.8(7) permits retention where compliance
        requires it.
        """
        result = SweepResult("purge_employee_references")

        rows = (
            self._db.table("employees_ref")
            .select("id,purge_after,redacted_at")
            .limit(self._limit)
            .execute()
        ).data

        for row in rows:
            if row.get("redacted_at") is not None:
                continue  # already erased
            if not _is_past(row.get("purge_after")):
                continue

            result.examined += 1
            try:
                if self._has_references(row["id"]):
                    self._redact_employee(row["id"])
                    action, method = "employee_ref.redacted", "redacted"
                else:
                    self._db.table("employees_ref").delete().eq(
                        "id", row["id"]
                    ).execute()
                    action, method = "employee_ref.deleted", "deleted"

                self._audit.record(
                    actor_type="system",
                    action=action,
                    entity_type="employee_ref",
                    entity_id=row["id"],
                    metadata={"method": method},
                )
                # Identifier only - the whole point was to remove the PII.
                logger.info("Employee reference %s %s", row["id"], method)
                result.changed += 1
            except Exception:
                logger.exception("Failed to erase employee reference %s", row["id"])
                result.failed += 1
                result.failures.append(row["id"])

        return result

    # =========================================================================
    # Orchestration
    # =========================================================================

    # =========================================================================
    # 7. Release document bytes past their promised life
    # =========================================================================

    def purge_expired_document_custody(self) -> SweepResult:
        """Delete held documents older than the retention cap, and fail their
        transfers.

        This sweep is the only thing standing behind a promise made to the
        employee in their own words. Consent notice v2.0.0 says that where
        documents pass through DocFlow, "if the transfer is not completed, they
        are deleted in any case within N days" - and N comes from the same
        setting this reads. Nothing else in the system enforces that sentence.

        The transfer is failed rather than left in progress. Once the bytes are
        gone it can never complete, and a transfer that sits looking live while
        being permanently unfinishable tells both companies nothing. An explicit
        failure code is something they can see and act on - the releasing
        company can start again, which is the only remaining route.

        Idempotent: a purged row no longer matches, because the query wants a
        storage path with no deletion recorded against it.
        """
        result = SweepResult("purge_expired_document_custody")
        cutoff = retention_cutoff()

        rows = (
            self._db.table("transfer_documents")
            .select("id,transfer_id,document_type,storage_path,storage_bytes,"
                    "uploaded_at,bytes_deleted_at")
            .limit(self._limit)
            .execute()
        ).data

        stranded: set[str] = set()

        for row in rows:
            if not row.get("storage_path") or row.get("bytes_deleted_at"):
                continue
            uploaded = _parse(row.get("uploaded_at"))
            # Fail closed on an unreadable timestamp: a document whose age
            # cannot be established is not evidence that it is young enough to
            # keep. Holding it longer is the outcome the cap exists to prevent.
            if uploaded is not None and uploaded > cutoff:
                continue

            result.examined += 1
            transfer_id = row["transfer_id"]
            try:
                purged = purge_document(
                    self._db,
                    self._audit,
                    row=row,
                    transfer_id=UUID(transfer_id),
                    reason=REASON_EXPIRED,
                    actor_type="system",
                )
                if purged:
                    result.changed += 1
                    stranded.add(transfer_id)
            except Exception:
                logger.exception(
                    "Failed to purge expired document %s", row["id"]
                )
                result.failed += 1
                result.failures.append(row["id"])

        for transfer_id in sorted(stranded):
            self._fail_stranded_transfer(transfer_id)

        if result.changed:
            self._audit.record(
                actor_type="system",
                action="transfer_document.purged_batch",
                entity_type="transfer_document",
                metadata={
                    "count": result.changed,
                    "transfers_failed": len(stranded),
                    "retention_days": settings.UPLOAD_FILE_RETENTION_DAYS,
                },
            )
        return result

    def _fail_stranded_transfer(self, transfer_id: str) -> None:
        """Fail a transfer whose documents were deleted before collection.

        Only from in_progress: a transfer that already reached a terminal state
        needs nothing, and the 0004 trigger would refuse the transition anyway.
        """
        rows = (
            self._db.table("transfers")
            .select("id,status")
            .eq("id", transfer_id)
            .limit(1)
            .execute()
        ).data
        if not rows or rows[0]["status"] != "in_progress":
            return

        try:
            (
                self._db.table("transfers")
                .update(
                    {
                        "status": "failed",
                        "failure_code": "documents_expired",
                        "failure_detail": (
                            "Documents were not collected within the retention "
                            "period and have been deleted."
                        ),
                    }
                )
                .eq("id", transfer_id)
                .execute()
            )
            self._audit.record(
                actor_type="system",
                action="transfer.failed",
                entity_type="transfer",
                entity_id=transfer_id,
                transfer_id=transfer_id,
                metadata={"failure_code": "documents_expired"},
            )
        except Exception:
            logger.exception(
                "Purged documents for transfer %s but could not fail it",
                transfer_id,
            )

    def run_all(self) -> list[SweepResult]:
        """Run every sweep in dependency order.

        Order matters: expiring transfers frees their tokens, and scheduling
        retention depends on transfers having reached a terminal state. A sweep
        that raises does not stop the others - a failure in cleanup must not
        block erasure, which has a legal deadline attached.
        """
        sweeps = (
            self.expire_consent_invitations,
            self.expire_lapsed_consents,
            self.expire_consent_tokens,
            self.purge_consent_tokens,
            self.schedule_employee_retention,
            self.purge_employee_references,
            self.purge_expired_document_custody,
        )

        results: list[SweepResult] = []
        for sweep in sweeps:
            try:
                results.append(sweep())
            except Exception:
                logger.exception("Sweep %s failed entirely", sweep.__name__)
                results.append(
                    SweepResult(name=sweep.__name__, failed=1, failures=["sweep_aborted"])
                )
        return results

    # =========================================================================
    # Internals
    # =========================================================================

    @staticmethod
    def _latest_activity(transfers: list[dict]) -> datetime | None:
        moments = []
        for transfer in transfers:
            for field_name in ("completed_at", "updated_at", "created_at"):
                moment = _parse(transfer.get(field_name))
                if moment:
                    moments.append(moment)
                    break
        return max(moments) if moments else None

    def _set_status(self, transfer_id: str, status: str) -> None:
        """Move a transfer's status.

        The database trigger validates the transition, so an illegal move
        raises rather than corrupting state - which is why this does not
        re-check the state machine itself.
        """
        (
            self._db.table("transfers")
            .update({"status": status})
            .eq("id", transfer_id)
            .execute()
        )

    def _invalidate_token(self, token_id: str, reason: str) -> None:
        (
            self._db.table("consent_tokens")
            .update(
                {
                    "invalidated_at": _now().isoformat(),
                    "invalidation_reason": reason,
                }
            )
            .eq("id", token_id)
            # Compare-and-set: never re-invalidate, never touch a consumed
            # token. This is what makes re-running harmless.
            .is_("consumed_at", "null")
            .is_("invalidated_at", "null")
            .execute()
        )

    def _invalidate_tokens_for(self, transfer_id: str, reason: str) -> None:
        rows = (
            self._db.table("consent_tokens")
            .select("id")
            .eq("transfer_id", transfer_id)
            .is_("consumed_at", "null")
            .is_("invalidated_at", "null")
            .execute()
        ).data
        for row in rows:
            self._invalidate_token(row["id"], reason)

    def _get_grant(self, transfer_id: str) -> dict | None:
        rows = (
            self._db.table("consents")
            .select("id,expires_at,kind")
            .eq("transfer_id", transfer_id)
            .eq("kind", "grant")
            .limit(1)
            .execute()
        ).data
        return rows[0] if rows else None

    def _is_withdrawn(self, grant_id: str) -> bool:
        return bool(
            (
                self._db.table("consents")
                .select("id")
                .eq("supersedes_id", grant_id)
                .limit(1)
                .execute()
            ).data
        )

    def _has_references(self, employee_ref_id: str) -> bool:
        """True if any transfer or consent still points at this employee."""
        for table in ("transfers", "consents"):
            rows = (
                self._db.table(table)
                .select("id")
                .eq("employee_ref_id", employee_ref_id)
                .limit(1)
                .execute()
            ).data
            if rows:
                return True
        return False

    def _redact_employee(self, employee_ref_id: str) -> None:
        """Overwrite identifying fields in place.

        The placeholders are shaped to satisfy the schema, which still requires
        a non-null, correctly formatted, uniquely hashed email. Both are derived
        from the row's own id, so they are structurally valid and permanently
        unlinkable to a person - the id reveals nothing the row did not already
        disclose by existing.
        """
        placeholder_email = f"erased+{employee_ref_id}@erased.invalid"
        placeholder_hash = hashlib.sha256(
            f"erased:{employee_ref_id}".encode("utf-8")
        ).hexdigest()

        (
            self._db.table("employees_ref")
            .update(
                {
                    "full_name": "[erased]",
                    "email": placeholder_email,
                    "email_hash": placeholder_hash,
                    "phone": None,
                    "phone_hash": None,
                    "employee_code": None,
                    "redacted_at": _now().isoformat(),
                }
            )
            .eq("id", employee_ref_id)
            # Never re-redact: the first redaction is the one that counts, and
            # its timestamp is the record of when erasure happened.
            .is_("redacted_at", "null")
            .execute()
        )
