"""Releasing document bytes: withdrawal, retention, and the shared primitive.

This is the only code standing behind a sentence the employee read in their own
consent notice - that documents passing through DocFlow are deleted once
collected, and in any case within a fixed number of days. Until it existed the
promise was made and nothing kept it.

So these tests care about two things beyond "the row changed": that the KEY is
destroyed rather than merely the object asked to go, and that a purge is safe to
repeat. Object stores have versioning, replication and snapshots, so a deletion
that leaves the key behind has not finished.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.services.audit_service import AuditService
from app.services.document_custody import (
    REASON_COLLECTED,
    REASON_EXPIRED,
    REASON_WITHDRAWN,
    held_documents,
    purge_document,
    purge_transfer_documents,
    retention_cutoff,
)
from tests.test_transfer import NEW_CO, OLD_CO, StubClient  # noqa: F401


@pytest.fixture
def db() -> StubClient:
    return StubClient()


@pytest.fixture
def audit(db: StubClient) -> AuditService:
    return AuditService(db)


@pytest.fixture
def removed(monkeypatch) -> list[str]:
    """Records which object keys were asked to go."""
    gone: list[str] = []
    import app.services.document_custody as custody

    monkeypatch.setattr(custody, "remove_blob", lambda path: gone.append(path))
    return gone


def _held(db: StubClient, transfer_id: str, doc="form_16", *, age_days=0) -> dict:
    uploaded = datetime.now(timezone.utc) - timedelta(days=age_days)
    row = {
        "id": str(uuid.uuid4()),
        "transfer_id": transfer_id,
        "document_type": doc,
        "status": "delivered",
        "sender_checksum": "a" * 64,
        "sender_size_bytes": 2048,
        "storage_path": f"transfers/{transfer_id}/{doc}/abc123",
        "storage_key_wrapped": "d3JhcHBlZA==",
        "storage_nonce": "bm9uY2U=",
        "storage_bytes": 2048,
        "uploaded_at": uploaded.isoformat(),
        "collected_at": None,
        "bytes_deleted_at": None,
        "bytes_delete_reason": None,
    }
    db.store["transfer_documents"].append(row)
    return row


# -----------------------------------------------------------------------------
# The primitive
# -----------------------------------------------------------------------------


def test_purging_destroys_the_key_not_only_the_object(db, audit, removed) -> None:
    """The property that makes deletion mean something.

    A blob whose key is gone is inert wherever a copy survives - a bucket
    version, a replica, a database backup. Removing the object alone relies on
    the storage provider having actually forgotten it.
    """
    transfer_id = str(uuid.uuid4())
    row = _held(db, transfer_id)

    assert purge_document(
        db, audit, row=row, transfer_id=uuid.UUID(transfer_id), reason=REASON_WITHDRAWN
    ) is True

    stored = db.store["transfer_documents"][0]
    assert stored["storage_key_wrapped"] is None, "the key survived the deletion"
    assert stored["bytes_deleted_at"]
    assert stored["bytes_delete_reason"] == REASON_WITHDRAWN
    assert removed == [row["storage_path"]]


def test_the_record_of_what_moved_survives_the_bytes(db, audit, removed) -> None:
    """Deleting the document is not deleting the evidence."""
    transfer_id = str(uuid.uuid4())
    row = _held(db, transfer_id)
    purge_document(
        db, audit, row=row, transfer_id=uuid.UUID(transfer_id), reason=REASON_EXPIRED
    )

    stored = db.store["transfer_documents"][0]
    assert stored["sender_checksum"] == "a" * 64
    assert stored["sender_size_bytes"] == 2048
    assert stored["document_type"] == "form_16"
    assert stored["uploaded_at"]


def test_purging_is_safe_to_repeat(db, audit, removed) -> None:
    """The sweep re-encounters rows, and a second withdrawal is possible.

    A cleanup path that fails on work already done stops before reaching the
    rest of the work.
    """
    transfer_id = str(uuid.uuid4())
    row = _held(db, transfer_id)
    assert purge_document(
        db, audit, row=row, transfer_id=uuid.UUID(transfer_id), reason=REASON_WITHDRAWN
    ) is True

    again = db.store["transfer_documents"][0]
    assert purge_document(
        db, audit, row=again, transfer_id=uuid.UUID(transfer_id), reason=REASON_EXPIRED
    ) is False
    assert len(removed) == 1, "the object was removed twice"
    assert again["bytes_delete_reason"] == REASON_WITHDRAWN, "the reason was rewritten"


def test_a_document_never_in_custody_is_a_no_op(db, audit, removed) -> None:
    transfer_id = str(uuid.uuid4())
    row = _held(db, transfer_id)
    row["storage_path"] = None
    assert purge_document(
        db, audit, row=row, transfer_id=uuid.UUID(transfer_id), reason=REASON_EXPIRED
    ) is False
    assert removed == []


def test_collection_records_when_it_was_taken(db, audit, removed) -> None:
    """collected_at, not receiver_checksum - the pair stays two parties' work."""
    transfer_id = str(uuid.uuid4())
    row = _held(db, transfer_id)
    purge_document(
        db,
        audit,
        row=row,
        transfer_id=uuid.UUID(transfer_id),
        reason=REASON_COLLECTED,
        mark_collected=True,
    )
    stored = db.store["transfer_documents"][0]
    assert stored["collected_at"]
    assert stored.get("receiver_checksum") is None


def test_an_unknown_reason_is_refused(db, audit) -> None:
    """The reason is a database enum; a typo should fail here, not in Postgres."""
    transfer_id = str(uuid.uuid4())
    row = _held(db, transfer_id)
    with pytest.raises(ValueError):
        purge_document(
            db, audit, row=row, transfer_id=uuid.UUID(transfer_id), reason="because"
        )


def test_an_audit_entry_names_the_reason_and_hides_the_path(db, audit, removed) -> None:
    transfer_id = str(uuid.uuid4())
    row = _held(db, transfer_id)
    purge_document(
        db, audit, row=row, transfer_id=uuid.UUID(transfer_id), reason=REASON_EXPIRED
    )

    entries = [
        e for e in db.store["audit_log"] if e["action"] == "transfer.document_purged"
    ]
    assert len(entries) == 1
    metadata = entries[0]["metadata"]
    assert metadata["reason"] == REASON_EXPIRED
    assert metadata["document_type"] == "form_16"
    assert "storage_path" not in metadata
    assert "abc123" not in str(metadata)


# -----------------------------------------------------------------------------
# Whole-transfer release
# -----------------------------------------------------------------------------


def test_every_held_document_is_released(db, audit, removed) -> None:
    transfer_id = str(uuid.uuid4())
    _held(db, transfer_id, "form_16")
    _held(db, transfer_id, "salary_slip")
    _held(db, transfer_id, "experience_letter")

    assert purge_transfer_documents(
        db, audit, transfer_id=uuid.UUID(transfer_id), reason=REASON_WITHDRAWN
    ) == 3
    assert held_documents(db, uuid.UUID(transfer_id)) == []
    assert len(removed) == 3


def test_one_failure_does_not_strand_the_others(db, audit, monkeypatch) -> None:
    """A partial release is worse than either outcome.

    The retention cap applies to every document, not to the first one that
    happened to work.
    """
    import app.services.document_custody as custody

    transfer_id = str(uuid.uuid4())
    _held(db, transfer_id, "form_16")
    _held(db, transfer_id, "salary_slip")
    _held(db, transfer_id, "experience_letter")

    calls: list[str] = []

    def sometimes_failing(path: str) -> None:
        calls.append(path)
        if "salary_slip" in path:
            raise RuntimeError("storage unreachable")

    monkeypatch.setattr(custody, "remove_blob", sometimes_failing)

    purged = purge_transfer_documents(
        db, audit, transfer_id=uuid.UUID(transfer_id), reason=REASON_WITHDRAWN
    )
    assert purged == 2
    assert len(calls) == 3, "a later document was skipped after one failed"

    # The one that failed at the storage step still had its key destroyed, so
    # the surviving blob cannot be read.
    failed_row = next(
        r for r in db.store["transfer_documents"] if r["document_type"] == "salary_slip"
    )
    assert failed_row["storage_key_wrapped"] is None


def test_a_transfer_holding_nothing_releases_nothing(db, audit, removed) -> None:
    assert purge_transfer_documents(
        db, audit, transfer_id=uuid.uuid4(), reason=REASON_EXPIRED
    ) == 0


# -----------------------------------------------------------------------------
# The retention cutoff
# -----------------------------------------------------------------------------


def test_the_cutoff_comes_from_configuration(monkeypatch) -> None:
    """The same number is stated verbatim to the employee in notice v2.0.0.

    Two copies of a promise drift apart, so this reads the setting rather than
    holding its own constant.
    """
    from app.core import config as config_module

    monkeypatch.setattr(
        config_module.settings, "UPLOAD_FILE_RETENTION_DAYS", 3, raising=False
    )
    age = datetime.now(timezone.utc) - retention_cutoff()
    assert 2.9 < age.total_seconds() / 86400 < 3.1
