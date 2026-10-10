"""Turning a parsed manifest into transfers.

WHAT RESUMING ACTUALLY MEANS HERE
---------------------------------
The design called this resumable, and the batch tables deliberately hold no
personal data. Those two things cannot both be true in the obvious way: to
continue a half-finished batch on its own, the platform would have to have kept
every row's name, address and former employer - which is exactly the second
copy of a manifest the schema was written to avoid.

So the platform does not resume by itself. It resumes when the operator
uploads the same file again:

  * The batch is identified by the SHA-256 of the uploaded bytes, so the same
    file finds the same batch rather than creating a second one.
  * Every row carries an idempotency key of "<batch_id>:<row_number>", so a row
    already created returns its existing transfer instead of making another.
  * Only rows still pending are processed.

The operator has the file. We do not, and should not. Re-uploading it is not a
workaround for missing state; it is the only version of this that does not
require holding a list of departing employees indefinitely.

An instance recycled mid-batch therefore leaves rows pending rather than lost,
and no employee is emailed twice as a result - consent requests are a separate,
explicit step.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from uuid import UUID

from app.core.exceptions import DocFlowError
from app.services.audit_service import AuditService
from app.services.batch_manifest import ParsedManifest
from app.services.transfer_service import TransferService

logger = logging.getLogger(__name__)

_CAMEL_BOUNDARY = re.compile(r"(?<!^)(?=[A-Z])")


class BatchService:
    """Persists a manifest's outcome and creates one transfer per row."""

    def __init__(
        self, db, audit: AuditService, transfers: TransferService
    ) -> None:
        self._db = db
        self._audit = audit
        self._transfers = transfers

    # =========================================================================
    # Persist
    # =========================================================================

    def create_or_resume(
        self,
        *,
        parsed: ParsedManifest,
        company_id: UUID,
        actor_type: str = "company_user",
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Find the batch this file already made, or persist a new one.

        Returns the batch row. Rows that failed validation are persisted as
        `failed` immediately: they are an outcome, not work to do, and writing
        them now means the counts are honest before any transfer exists.
        """
        existing = self._find_by_hash(company_id, parsed.content_hash)
        if existing is not None:
            if existing["status"] == "completed":
                # Nothing to do. Returning it rather than refusing means an
                # accidental double upload is a no-op instead of an error.
                logger.info(
                    "Manifest re-uploaded for completed batch %s; no action",
                    existing["id"],
                )
            else:
                logger.info(
                    "Manifest re-uploaded; resuming batch %s", existing["id"]
                )
            return existing

        batch = (
            self._db.table("transfer_batches")
            .insert(
                {
                    "company_id": str(company_id),
                    "row_count": parsed.total,
                    "content_hash": parsed.content_hash,
                    "created_by": str(actor_id) if actor_id else None,
                }
            )
            .execute()
        ).data[0]

        rows = [
            {
                "batch_id": batch["id"],
                "row_number": row.row_number,
                "status": "pending",
            }
            for row in parsed.rows
        ] + [
            {
                "batch_id": batch["id"],
                "row_number": error.row_number,
                "status": "failed",
                "error_code": error.code,
                "error_detail": error.detail,
            }
            for error in parsed.errors
        ]

        if rows:
            self._db.table("transfer_batch_rows").insert(rows).execute()

        self._audit.record(
        # Taken from the caller, never inferred. Both credential paths always
        # set actor_id - a key id or a user id - so an `if actor_id` test was
        # always true and recorded every API-key action as a person, with
        # actor_id pointing at a key. AuditService never raises, so nothing
        # objected.
            actor_type=actor_type,
            actor_id=actor_id,
            action="batch.created",
            entity_type="transfer_batch",
            entity_id=batch["id"],
            company_id=company_id,
            request_id=request_id,
            # Counts only. The manifest is not described here any more than it
            # is stored.
            metadata={
                "row_count": parsed.total,
                "accepted": len(parsed.rows),
                "rejected": len(parsed.errors),
            },
        )

        logger.info(
            "Batch %s persisted: %s rows, %s rejected at validation",
            batch["id"],
            parsed.total,
            len(parsed.errors),
        )
        return batch

    # =========================================================================
    # Process
    # =========================================================================

    def process(
        self,
        *,
        batch: dict,
        parsed: ParsedManifest,
        company_id: UUID,
        actor_type: str = "company_user",
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Create a transfer for every row still pending. Safe to call twice.

        Never raises. A batch is a set of independent rows, and one failing
        must not stop the rest - including a failure nobody anticipated, which
        is recorded against its row and logged rather than ending the run.
        """
        batch_id = batch["id"]

        if batch["status"] == "completed":
            return batch

        self._db.table("transfer_batches").update(
            {"status": "processing", "started_at": self._now()}
        ).eq("id", batch_id).eq("status", "pending").execute()

        pending = self._pending_row_numbers(batch_id)
        if pending:
            by_number = {row.row_number: row for row in parsed.rows}
            for row_number in sorted(pending):
                row = by_number.get(row_number)
                if row is None:
                    # The file no longer contains a line this batch expected,
                    # so it is not the same manifest. Stop rather than guess:
                    # a partially-matching file is the operator's mistake to
                    # correct, and continuing would mix two manifests.
                    self._fail_row(
                        batch_id,
                        row_number,
                        "row_missing_on_resume",
                        "This row was not present in the re-uploaded file.",
                    )
                    continue

                self._process_row(
                    batch_id=batch_id,
                    row_number=row_number,
                    payload=row.payload,
                    company_id=company_id,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    request_id=request_id,
                )

        return self._finalise(
            batch_id, company_id=company_id, actor_type=actor_type, actor_id=actor_id,
            request_id=request_id
        )

    def _process_row(
        self,
        *,
        batch_id: str,
        row_number: int,
        payload,
        company_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        request_id: str | None,
    ) -> None:
        """One row, through the ordinary create path.

        create_transfer is called unchanged. It carries the verification gate,
        the self-transfer refusal, endpoint validation, employee matching on
        the blind index, the document cap and the audit entry - and a second
        implementation of any of that would drift from this one silently.
        """
        # Idempotency is what makes a re-upload safe: a row already created
        # returns its existing transfer rather than a second one.
        keyed = payload.model_copy(
            update={"idempotency_key": f"{batch_id}:{row_number}"}
        )

        try:
            transfer = self._transfers.create_transfer(
                payload=keyed,
                requesting_company_id=company_id,
                actor_id=actor_id,
                request_id=request_id,
            )
        except DocFlowError as exc:
            # Domain refusals are expected outcomes: an unverified counterparty,
            # a company that no longer qualifies. The message is written for a
            # caller and names no employee.
            self._fail_row(
                batch_id, row_number, _code_for(exc), str(exc.message)[:500]
            )
            return
        except Exception:
            # Anything else is ours. The row records that it did not work; the
            # detail goes to the log, where it can name internals safely.
            logger.exception(
                "Unexpected failure creating row %s of batch %s",
                row_number,
                batch_id,
            )
            self._fail_row(
                batch_id,
                row_number,
                "unexpected_error",
                "This row could not be created. The problem has been logged.",
            )
            return

        self._db.table("transfer_batch_rows").update(
            {"status": "created", "transfer_id": transfer["id"]}
        ).eq("batch_id", batch_id).eq("row_number", row_number).execute()

    # =========================================================================
    # Consent
    # =========================================================================

    def request_consents(
        self,
        *,
        batch_id: str,
        company_id: UUID,
        consents,
        reserve,
        actor_type: str = "company_user",
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Ask every employee on this batch for consent. One email each.

        DPDP consent is specific, informed and individual, so a batch of fifty
        is fifty separate decisions - each of which may be refused or narrowed.
        There is no bulk consent and this does not invent one; it saves the
        operator fifty clicks, nothing more.

        ONLY TRANSFERS THAT HAVE NEVER BEEN ASKED
        -----------------------------------------
        Rows whose transfer has already moved past 'requested' are skipped. A
        second pass over a batch must not re-send to people who already have a
        live request: re-asking one person is a deliberate act and belongs on
        the per-transfer endpoint, where the durable per-transfer budget is the
        thing standing between an employee and repeated mail.

        `reserve` returns False when the company's hourly consent budget is
        spent. Bulk consumes THE SAME budget as the interactive endpoint, one
        unit per email - a separate allowance would make this a way around the
        limit rather than a use of it. When it runs out the remainder are left
        untouched and reported, so the operator calls again in the next window
        rather than discovering silence.
        """
        # The batch must belong to the caller, checked before anything is sent.
        #
        # create_consent_request refuses a company that is not a party to the
        # transfer, so this is not the only thing standing between a stranger
        # and an employee's inbox - but it is the one that stops a company
        # addressing a batch that is not theirs. Without it, the releasing
        # company named on a manifest could drive the receiving company's whole
        # batch, which is nobody's intent and is not how the batch is scoped
        # anywhere else.
        self._assert_owner(batch_id, company_id)

        rows = (
            self._db.table("transfer_batch_rows")
            .select("row_number,transfer_id")
            .eq("batch_id", batch_id)
            .eq("status", "created")
            .order("row_number")
            .execute()
        ).data

        statuses = self._transfer_statuses([r["transfer_id"] for r in rows])

        requested = skipped = failed = deferred = 0
        budget_spent = False

        for row in rows:
            transfer_id = row["transfer_id"]

            if statuses.get(transfer_id) != "requested":
                skipped += 1
                continue

            if budget_spent or not reserve():
                budget_spent = True
                deferred += 1
                continue

            try:
                consents.create_consent_request(
                    transfer_id=UUID(transfer_id),
                    requesting_company_id=company_id,
                    actor_id=actor_id,
                    request_id=request_id,
                )
                requested += 1
            except DocFlowError as exc:
                # One employee's request failing must not stop the rest. The
                # reason is logged against the transfer, not the person.
                logger.info(
                    "Consent request refused for transfer %s in batch %s: %s",
                    transfer_id,
                    batch_id,
                    type(exc).__name__,
                )
                failed += 1
            except Exception:
                logger.exception(
                    "Unexpected failure requesting consent for transfer %s",
                    transfer_id,
                )
                failed += 1

        summary = {
            "requested": requested,
            "skipped": skipped,
            "failed": failed,
            "deferred": deferred,
        }

        self._audit.record(
        # Taken from the caller, never inferred. Both credential paths always
        # set actor_id - a key id or a user id - so an `if actor_id` test was
        # always true and recorded every API-key action as a person, with
        # actor_id pointing at a key. AuditService never raises, so nothing
        # objected.
            actor_type=actor_type,
            actor_id=actor_id,
            action="batch.consent_requested",
            entity_type="transfer_batch",
            entity_id=batch_id,
            company_id=company_id,
            request_id=request_id,
            metadata=summary,
        )

        logger.info("Batch %s consent pass: %s", batch_id, summary)
        return summary

    def _assert_owner(self, batch_id: str, company_id: UUID) -> None:
        """Same answer as a missing batch: 404, never 403."""
        from app.core.exceptions import NotFoundError

        rows = (
            self._db.table("transfer_batches")
            .select("id")
            .eq("id", batch_id)
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            logger.warning(
                "Company %s attempted to drive batch %s it does not own",
                company_id,
                batch_id,
            )
            raise NotFoundError("Batch not found.")

    def _transfer_statuses(self, transfer_ids: list) -> dict:
        wanted = [tid for tid in transfer_ids if tid]
        if not wanted:
            return {}
        rows = (
            self._db.table("transfers")
            .select("id,status")
            .in_("id", wanted)
            .execute()
        ).data
        return {row["id"]: row["status"] for row in rows}

    # =========================================================================
    # Internals
    # =========================================================================

    def _finalise(
        self,
        batch_id: str,
        *,
        company_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        request_id: str | None,
    ) -> dict:
        """Set the terminal status from what the ROWS say.

        Counted from the database rather than from a tally kept during the run,
        so a batch finished across two attempts reports what actually happened
        rather than what this attempt did.
        """
        rows = (
            self._db.table("transfer_batch_rows")
            .select("status")
            .eq("batch_id", batch_id)
            .execute()
        ).data

        created = sum(1 for row in rows if row["status"] == "created")
        failed = sum(1 for row in rows if row["status"] == "failed")
        still_pending = sum(1 for row in rows if row["status"] == "pending")

        if still_pending:
            # Left mid-flight. Deliberately not marked terminal: the operator
            # re-uploads and the remaining rows are picked up.
            logger.warning(
                "Batch %s still has %s pending rows after processing",
                batch_id,
                still_pending,
            )
            return self._get(batch_id)

        # These follow the table's CHECK constraints exactly; a status that
        # disagreed with the counts would be rejected by the database, which is
        # the point of having them there.
        if created and failed:
            status = "partially_failed"
        elif created:
            status = "completed"
        else:
            status = "failed"

        updated = (
            self._db.table("transfer_batches")
            .update(
                {
                    "status": status,
                    "created_count": created,
                    "failed_count": failed,
                    "finished_at": self._now(),
                }
            )
            .eq("id", batch_id)
            .execute()
        ).data[0]

        self._audit.record(
        # Taken from the caller, never inferred. Both credential paths always
        # set actor_id - a key id or a user id - so an `if actor_id` test was
        # always true and recorded every API-key action as a person, with
        # actor_id pointing at a key. AuditService never raises, so nothing
        # objected.
            actor_type=actor_type,
            actor_id=actor_id,
            action="batch.finished",
            entity_type="transfer_batch",
            entity_id=batch_id,
            company_id=company_id,
            request_id=request_id,
            outcome="success" if status == "completed" else "failure",
            metadata={"status": status, "created": created, "failed": failed},
        )

        logger.info(
            "Batch %s finished: %s created, %s failed", batch_id, created, failed
        )
        return updated

    def _fail_row(
        self, batch_id: str, row_number: int, code: str, detail: str
    ) -> None:
        self._db.table("transfer_batch_rows").update(
            {"status": "failed", "error_code": code[:64], "error_detail": detail[:500]}
        ).eq("batch_id", batch_id).eq("row_number", row_number).execute()

    def _pending_row_numbers(self, batch_id: str) -> list[int]:
        rows = (
            self._db.table("transfer_batch_rows")
            .select("row_number")
            .eq("batch_id", batch_id)
            .eq("status", "pending")
            .execute()
        ).data
        return [row["row_number"] for row in rows]

    def _find_by_hash(self, company_id: UUID, content_hash: str) -> dict | None:
        rows = (
            self._db.table("transfer_batches")
            .select("*")
            .eq("company_id", str(company_id))
            .eq("content_hash", content_hash)
            .limit(1)
            .execute()
        ).data
        return rows[0] if rows else None

    def _get(self, batch_id: str) -> dict:
        return (
            self._db.table("transfer_batches")
            .select("*")
            .eq("id", batch_id)
            .limit(1)
            .execute()
        ).data[0]

    def get_batch(self, *, batch_id: UUID, company_id: UUID) -> dict:
        """A batch and its rows, for the company that uploaded it."""
        rows = (
            self._db.table("transfer_batches")
            .select("*")
            .eq("id", str(batch_id))
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            # Same answer whether it belongs to someone else or does not exist.
            from app.core.exceptions import NotFoundError

            raise NotFoundError("Batch not found.")

        batch = rows[0]
        # An explicit shape, not the raw row. content_hash identifies the
        # uploaded file and created_by names a user; neither is the caller's
        # business, and the response model forbidding extras would reject them
        # anyway - which is the schema telling us not to spread rows into it.
        public = {
            "id": batch["id"],
            "status": batch["status"],
            "row_count": batch["row_count"],
            "created_count": batch["created_count"],
            "failed_count": batch["failed_count"],
            "created_at": batch["created_at"],
            "started_at": batch.get("started_at"),
            "finished_at": batch.get("finished_at"),
        }
        rows = (
            self._db.table("transfer_batch_rows")
            .select("row_number,status,transfer_id,error_code,error_detail")
            .eq("batch_id", str(batch_id))
            .order("row_number")
            .execute()
        ).data

        # Where each created transfer has got to. Without it the batch view
        # answers "did the row become a transfer" and stops - which is the
        # least interesting question once fifty of them are waiting on fifty
        # separate consent decisions.
        statuses = self._transfer_statuses([r["transfer_id"] for r in rows])
        for row in rows:
            row["transfer_status"] = statuses.get(row["transfer_id"])

        public["rows"] = rows
        return public

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()


def _code_for(exc: DocFlowError) -> str:
    """CompanyNotEligibleError -> company_not_eligible.

    Derived rather than mapped, so a new refusal in create_transfer arrives
    here with a usable code instead of falling into a generic bucket.
    """
    name = type(exc).__name__.removesuffix("Error")
    return _CAMEL_BOUNDARY.sub("_", name).lower()[:64]
