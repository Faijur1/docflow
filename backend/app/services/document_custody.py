"""Releasing document bytes the platform is holding.

WHY THIS IS NOT A METHOD ON A SERVICE
-------------------------------------
Three callers need it independently: the consent flow when an employee
withdraws, the retention sweep when the cap is reached, and the transfer flow
when the receiving company collects. Hanging it off TransferService would mean
ConsentService holding a TransferService it has no other use for, so it lives
here and takes the db and audit handles the way the sweeps do.

THE ORDER OF OPERATIONS IS THE WHOLE DESIGN
-------------------------------------------
The key is destroyed in the database FIRST, then the object is removed from
storage. That order is not arbitrary:

  * If the object removal fails after the key is gone, the blob survives and is
    undecryptable - by us, or by anyone who later takes the database or a backup
    of it. The promise still holds.
  * Reversed, a failure would leave a row still holding the key for an object
    that no longer exists: the bookkeeping broken in the direction that matters,
    and a document we claim to hold and cannot produce.

Object stores have versioning, replication and snapshots, so "we asked it to
delete" is a weaker claim than "it is gone". Destroying the key is what makes
the weaker claim sufficient.

WHAT SURVIVES
-------------
The checksums, sizes and timestamps stay. They are the evidence of what moved
and when, and the point of deleting the bytes is that the record of the transfer
outlives the documents themselves. Only the content, and the means to read it,
are removed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from supabase import Client

from app.core.config import settings
from app.core.document_storage import remove as remove_blob
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)

# Matches the transfer_documents_delete_reason_known constraint in 0014.
PurgeReason = str
REASON_COLLECTED = "collected"
REASON_WITHDRAWN = "withdrawn"
REASON_EXPIRED = "expired"
REASON_FAILED = "failed"

_VALID_REASONS = frozenset(
    {REASON_COLLECTED, REASON_WITHDRAWN, REASON_EXPIRED, REASON_FAILED}
)


def held_documents(db: Client, transfer_id: UUID) -> list[dict]:
    """Documents for one transfer whose bytes the platform still holds."""
    rows = (
        db.table("transfer_documents")
        .select("id,document_type,storage_path,storage_bytes,bytes_deleted_at")
        .eq("transfer_id", str(transfer_id))
        .execute()
    ).data
    return [
        row
        for row in rows
        if row.get("storage_path") and not row.get("bytes_deleted_at")
    ]


def purge_document(
    db: Client,
    audit: AuditService,
    *,
    row: dict,
    transfer_id: UUID,
    reason: PurgeReason,
    company_id: UUID | str | None = None,
    actor_type: str = "system",
    actor_id: UUID | str | None = None,
    request_id: str | None = None,
    mark_collected: bool = False,
) -> bool:
    """Destroy one document's key and remove its blob.

    Returns True if this call did the work, False if there was nothing to do.
    Never raises for a document that is already gone: the sweep re-encounters
    rows it has seen, a second withdrawal is possible, and a cleanup path that
    fails on work already done stops before reaching the rest.

    Requires no encryption key. That matters: a deployment which has lost its
    master key can still honour the retention promise, which is the right
    property for the path whose job is destruction.
    """
    if reason not in _VALID_REASONS:
        raise ValueError(f"Unknown purge reason: {reason!r}")

    if not row.get("storage_path") or row.get("bytes_deleted_at"):
        return False

    now = datetime.now(timezone.utc).isoformat()
    payload: dict = {
        "bytes_deleted_at": now,
        "bytes_delete_reason": reason,
        # The shred. The 0014 CHECK requires this to be null once deleted, so
        # the marker and the destruction cannot come apart.
        "storage_key_wrapped": None,
    }
    if mark_collected:
        payload["collected_at"] = now

    db.table("transfer_documents").update(payload).eq("id", row["id"]).execute()

    # Only now, with the key already unrecoverable.
    remove_blob(row["storage_path"])

    audit.record(
        actor_type=actor_type,
        actor_id=actor_id,
        action="transfer.document_purged",
        entity_type="transfer_document",
        entity_id=str(row["id"]),
        company_id=company_id,
        transfer_id=transfer_id,
        request_id=request_id,
        # Never the storage path, and never a checksum. This record is readable
        # by both companies; an object key in it is a value that escapes.
        metadata={
            "document_type": row["document_type"],
            "reason": reason,
            "size_bytes": row.get("storage_bytes"),
        },
    )

    logger.info(
        "Purged document %s for transfer %s (%s)",
        row["document_type"],
        transfer_id,
        reason,
    )
    return True


def purge_transfer_documents(
    db: Client,
    audit: AuditService,
    *,
    transfer_id: UUID,
    reason: PurgeReason,
    company_id: UUID | str | None = None,
    actor_type: str = "system",
    actor_id: UUID | str | None = None,
    request_id: str | None = None,
) -> int:
    """Release every byte held for one transfer. Returns how many were purged.

    Each document is attempted independently. One failure must not leave the
    rest in custody - a partial release is worse than either outcome, and the
    retention cap applies to every document rather than to the first one that
    happened to work.
    """
    purged = 0
    for row in held_documents(db, transfer_id):
        try:
            if purge_document(
                db,
                audit,
                row=row,
                transfer_id=transfer_id,
                reason=reason,
                company_id=company_id,
                actor_type=actor_type,
                actor_id=actor_id,
                request_id=request_id,
            ):
                purged += 1
        except Exception:
            # Logged, not raised: the caller is usually cancelling a transfer or
            # recording a withdrawal, and that must complete even if one blob
            # resists. The retention sweep picks up whatever is left.
            logger.exception(
                "Failed to purge document %s for transfer %s",
                row.get("document_type"),
                transfer_id,
            )
    return purged


def retention_cutoff() -> datetime:
    """The moment before which held bytes are past their promised life.

    Read from configuration rather than written here, because the same number is
    stated to the employee verbatim in consent notice v2.0.0. Two copies of a
    promise drift apart.
    """
    return datetime.now(timezone.utc) - timedelta(
        days=settings.UPLOAD_FILE_RETENTION_DAYS
    )
