"""The two deletion paths that can fire today: withdrawal, and the retention cap.

The primitive is covered in test_document_custody.py. This is about the wiring -
whether the promise in consent notice v2.0.0 is actually reached from the places
that should reach it. A purge function nothing calls keeps nothing.

Collection is the third path and is not here, because collection does not exist
yet. Piece 5 adds the caller; the primitive it will call is already tested.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.services.audit_service import AuditService
from app.services.document_custody import REASON_COLLECTED, REASON_EXPIRED, REASON_WITHDRAWN
from tests.test_consent import (  # noqa: F401
    EMPLOYEE,
    FROM_CO,
    TO_CO,
    TRANSFER,
    CapturingNotifier,
)
from tests.test_consent import StubClient as ConsentStub
from tests.test_transfer import StubClient


@pytest.fixture
def removed(monkeypatch) -> list[str]:
    gone: list[str] = []
    import app.services.document_custody as custody

    monkeypatch.setattr(custody, "remove_blob", lambda path: gone.append(path))
    return gone


class _Resolved:
    """The two fields _handle_post_withdrawal reads."""

    def __init__(self, transfer: dict, employee_id: str) -> None:
        self.transfer = transfer
        self.employee = {"id": employee_id}


def _custody_row(transfer_id: str, doc: str = "form_16", **overrides) -> dict:
    row = {
        "id": str(uuid.uuid4()),
        "transfer_id": transfer_id,
        "document_type": doc,
        "status": "delivered",
        "sender_checksum": "a" * 64,
        "sender_size_bytes": 1024,
        "storage_path": f"transfers/{transfer_id}/{doc}/xyz789",
        "storage_key_wrapped": "d3JhcHBlZA==",
        "storage_nonce": "bm9uY2U=",
        "storage_bytes": 1024,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "collected_at": None,
        "bytes_deleted_at": None,
        "bytes_delete_reason": None,
    }
    row.update(overrides)
    return row


# -----------------------------------------------------------------------------
# Path 1: withdrawal
# -----------------------------------------------------------------------------


def _withdraw(db, transfer: dict) -> None:
    from app.services.consent_service import ConsentService

    service = ConsentService(db, AuditService(db), CapturingNotifier())
    service._handle_post_withdrawal(_Resolved(transfer, EMPLOYEE))


def test_withdrawal_releases_held_documents(removed) -> None:
    """Notice v2.0.0 promises this in the employee's own reading.

    Before this wiring, withdrawal cancelled the transfer and left the files
    sitting in the bucket - the promise made, and nothing keeping it.
    """
    db = ConsentStub()
    transfer = {
        "id": TRANSFER,
        "from_company_id": FROM_CO,
        "to_company_id": TO_CO,
        "employee_ref_id": EMPLOYEE,
        "requested_documents": ["form_16"],
        "status": "in_progress",
    }
    db.store["transfers"] = [transfer]
    db.store["transfer_documents"] = [_custody_row(TRANSFER)]

    _withdraw(db, transfer)

    row = db.store["transfer_documents"][0]
    assert row["bytes_deleted_at"], "withdrawal left the documents in custody"
    assert row["storage_key_wrapped"] is None, "the key survived"
    assert row["bytes_delete_reason"] == REASON_WITHDRAWN
    assert removed == [f"transfers/{TRANSFER}/form_16/xyz789"]


def test_withdrawal_still_stops_the_transfer(removed) -> None:
    """Releasing the bytes must not replace halting the transfer."""
    db = ConsentStub()
    transfer = {
        "id": TRANSFER,
        "from_company_id": FROM_CO,
        "to_company_id": TO_CO,
        "employee_ref_id": EMPLOYEE,
        "requested_documents": ["form_16"],
        "status": "in_progress",
    }
    db.store["transfers"] = [transfer]
    db.store["transfer_documents"] = [_custody_row(TRANSFER)]

    _withdraw(db, transfer)

    assert db.store["transfers"][0]["status"] == "failed"
    assert db.store["transfers"][0]["failure_code"] == "consent_withdrawn"


def test_withdrawal_leaves_collected_documents_alone(removed) -> None:
    """The notice says withdrawal cannot recall what was already delivered.

    A collected document has no bytes left to release, and re-marking it would
    imply a recall that did not happen.
    """
    db = ConsentStub()
    transfer = {
        "id": TRANSFER,
        "from_company_id": FROM_CO,
        "to_company_id": TO_CO,
        "employee_ref_id": EMPLOYEE,
        "requested_documents": ["form_16"],
        "status": "in_progress",
    }
    settled = datetime.now(timezone.utc).isoformat()
    db.store["transfers"] = [transfer]
    db.store["transfer_documents"] = [
        _custody_row(
            TRANSFER,
            storage_key_wrapped=None,
            collected_at=settled,
            bytes_deleted_at=settled,
            bytes_delete_reason=REASON_COLLECTED,
        )
    ]

    _withdraw(db, transfer)

    row = db.store["transfer_documents"][0]
    assert row["bytes_delete_reason"] == REASON_COLLECTED, "the record was rewritten"
    assert removed == [], "storage was asked to remove bytes already gone"


def test_withdrawal_before_any_upload_is_harmless(removed) -> None:
    db = ConsentStub()
    transfer = {
        "id": TRANSFER,
        "from_company_id": FROM_CO,
        "to_company_id": TO_CO,
        "employee_ref_id": EMPLOYEE,
        "requested_documents": ["form_16"],
        "status": "consented",
    }
    db.store["transfers"] = [transfer]
    db.store["transfer_documents"] = []

    _withdraw(db, transfer)

    assert db.store["transfers"][0]["status"] == "cancelled"
    assert removed == []


# -----------------------------------------------------------------------------
# Path 2: the retention cap
# -----------------------------------------------------------------------------


@pytest.fixture
def sweeps(removed):
    from app.jobs.sweeps import SweepService

    db = StubClient()
    return SweepService(db, AuditService(db)), db


def _aged(db, transfer_id: str, days: int, doc: str = "form_16") -> dict:
    row = _custody_row(transfer_id, doc)
    row["uploaded_at"] = (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).isoformat()
    db.store["transfer_documents"].append(row)
    return row


def test_the_sweep_releases_documents_past_the_cap(sweeps, removed) -> None:
    service, db = sweeps
    transfer_id = str(uuid.uuid4())
    db.store["transfers"] = [{"id": transfer_id, "status": "in_progress"}]
    _aged(db, transfer_id, days=8)

    result = service.purge_expired_document_custody()

    assert result.changed == 1
    row = db.store["transfer_documents"][0]
    assert row["bytes_delete_reason"] == REASON_EXPIRED
    assert row["storage_key_wrapped"] is None
    assert len(removed) == 1


def test_the_sweep_leaves_documents_inside_the_cap(sweeps, removed) -> None:
    service, db = sweeps
    transfer_id = str(uuid.uuid4())
    db.store["transfers"] = [{"id": transfer_id, "status": "in_progress"}]
    _aged(db, transfer_id, days=2)

    assert service.purge_expired_document_custody().changed == 0
    assert db.store["transfer_documents"][0]["storage_key_wrapped"] is not None
    assert removed == []


def test_an_expired_transfer_is_failed_visibly(sweeps, removed) -> None:
    """Once the bytes are gone the transfer can never complete.

    Left in progress it would show both companies something live and
    permanently unfinishable, with nothing saying why.
    """
    service, db = sweeps
    transfer_id = str(uuid.uuid4())
    db.store["transfers"] = [{"id": transfer_id, "status": "in_progress"}]
    _aged(db, transfer_id, days=9)

    service.purge_expired_document_custody()

    transfer = db.store["transfers"][0]
    assert transfer["status"] == "failed"
    assert transfer["failure_code"] == "documents_expired"
    assert transfer["failure_detail"]


def test_a_terminal_transfer_is_not_re_failed(sweeps, removed) -> None:
    """The 0004 trigger would refuse it; not attempting is the honest version."""
    service, db = sweeps
    transfer_id = str(uuid.uuid4())
    db.store["transfers"] = [{"id": transfer_id, "status": "completed"}]
    _aged(db, transfer_id, days=9)

    service.purge_expired_document_custody()

    assert db.store["transfers"][0]["status"] == "completed"
    # The cap applies regardless of the transfer's state, so the bytes still go.
    assert db.store["transfer_documents"][0]["bytes_deleted_at"]


def test_the_sweep_is_idempotent(sweeps, removed) -> None:
    service, db = sweeps
    transfer_id = str(uuid.uuid4())
    db.store["transfers"] = [{"id": transfer_id, "status": "in_progress"}]
    _aged(db, transfer_id, days=8)

    first = service.purge_expired_document_custody()
    second = service.purge_expired_document_custody()

    assert (first.changed, second.changed) == (1, 0)
    assert len(removed) == 1


def test_an_unreadable_upload_timestamp_fails_closed(sweeps, removed) -> None:
    """A document whose age cannot be established is not evidence of youth.

    Keeping it is the outcome the cap exists to prevent.
    """
    service, db = sweeps
    transfer_id = str(uuid.uuid4())
    db.store["transfers"] = [{"id": transfer_id, "status": "in_progress"}]
    row = _aged(db, transfer_id, days=0)
    row["uploaded_at"] = "not-a-timestamp"

    assert service.purge_expired_document_custody().changed == 1
    assert len(removed) == 1


def test_the_sweep_needs_no_encryption_key(sweeps, removed, monkeypatch) -> None:
    """Deletion never decrypts.

    A deployment that has LOST its master key must still honour the retention
    promise - which is the right property for the path whose job is destruction.
    """
    from app.core import document_crypto

    monkeypatch.setattr(
        document_crypto.settings, "DOCUMENT_ENCRYPTION_KEY", None, raising=False
    )
    service, db = sweeps
    transfer_id = str(uuid.uuid4())
    db.store["transfers"] = [{"id": transfer_id, "status": "in_progress"}]
    _aged(db, transfer_id, days=8)

    assert service.purge_expired_document_custody().changed == 1
    assert len(removed) == 1


def test_the_sweep_is_registered_in_run_all(sweeps, removed) -> None:
    """A sweep nobody runs enforces nothing."""
    service, _ = sweeps
    names = [r.name for r in service.run_all()]
    assert "purge_expired_document_custody" in names
