"""Collecting a held document.

The property that matters most here is ORDER. Consent notice v2.0.0 promises the
employee that documents are deleted as soon as the receiving company has them,
and the obvious way to implement that deletes the document before anyone has it -
the one mistake in this flow that cannot be recovered from except by asking the
releasing company to upload again.

So these tests check that the bytes are still present when the document is
handed over, and gone after; that a failure anywhere in the path leaves the
document intact and collectable; and that a cleanup stumble does not turn a
successful download into a failed one.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core import document_crypto
from app.core.document_crypto import encrypt_document, generate_master_key
from app.services.audit_service import AuditService
from app.services.document_custody import REASON_COLLECTED
from app.services.transfer_service import (
    ConsentRequiredError,
    DocumentCustodyUnavailableError,
    DocumentNotHeldError,
    DocumentScopeError,
    NotATransferPartyError,
    TransferService,
    TransferStateError,
)
from tests.test_transfer import (  # noqa: F401
    ACTOR,
    NEW_CO,
    OLD_CO,
    StubClient,
    connector,
    db,
)

PDF = b"%PDF-1.7\nthe actual document bytes\n%%EOF\n"
DOC = "salary_slip"


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(
        document_crypto.settings,
        "DOCUMENT_ENCRYPTION_KEY",
        generate_master_key(),
        raising=False,
    )


@pytest.fixture
def blobs(monkeypatch) -> dict:
    """A stand-in bucket, shared by the service and the custody module."""
    store: dict[str, bytes] = {}
    import app.services.document_custody as custody
    import app.services.transfer_service as service_module

    monkeypatch.setattr(service_module, "fetch_blob", lambda path: store[path])
    monkeypatch.setattr(service_module, "store_blob", store.__setitem__)
    monkeypatch.setattr(service_module, "remove_blob", lambda path: store.pop(path, None))
    monkeypatch.setattr(custody, "remove_blob", lambda path: store.pop(path, None))
    return store


@pytest.fixture
def service(db: StubClient, connector) -> TransferService:
    return TransferService(db, AuditService(db), connector)


def _held(db: StubClient, blobs: dict, *, scope=(DOC,), status="in_progress",
          endpoint=None, media_type="application/pdf") -> str:
    """A transfer with one document already in custody."""
    transfer_id = str(uuid.uuid4())
    db.store["transfers"].append(
        {
            "id": transfer_id,
            "from_company_id": OLD_CO,
            "to_company_id": NEW_CO,
            "employee_ref_id": str(uuid.uuid4()),
            "requested_documents": list(scope),
            "status": status,
            "metadata": {"delivery_endpoint": endpoint} if endpoint else {},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    db.store["consents"].append(
        {
            "id": str(uuid.uuid4()),
            "transfer_id": transfer_id,
            "kind": "grant",
            "scope_documents": list(scope),
            "consent_text_version": "v2.0.0",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
            "supersedes_id": None,
        }
    )
    sealed = encrypt_document(PDF, transfer_id=transfer_id, document_type=DOC)
    path = f"transfers/{transfer_id}/{DOC}/objkey"
    blobs[path] = sealed.ciphertext
    db.store["transfer_documents"].append(
        {
            "id": str(uuid.uuid4()),
            "transfer_id": transfer_id,
            "document_type": DOC,
            "status": "delivered",
            "sender_checksum": "a" * 64,
            "sender_size_bytes": len(PDF),
            "receiver_checksum": None,
            "storage_path": path,
            "storage_key_wrapped": sealed.wrapped_key,
            "storage_nonce": sealed.nonce,
            "storage_bytes": len(PDF),
            "media_type": media_type,
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
            "collected_at": None,
            "bytes_deleted_at": None,
            "bytes_delete_reason": None,
        }
    )
    return transfer_id


def _collect(service, transfer_id, *, company=NEW_CO, doc=DOC):
    return service.collect_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(company),
        document_type=doc,
        actor_id=ACTOR,
    )


# -----------------------------------------------------------------------------
# It hands over the right bytes
# -----------------------------------------------------------------------------


def test_the_document_comes_back_exactly(service, db, blobs) -> None:
    transfer_id = _held(db, blobs)
    plaintext, media_type, _row = _collect(service, transfer_id)
    assert plaintext == PDF
    assert media_type == "application/pdf"


def test_the_stored_media_type_is_used_not_a_guess(service, db, blobs) -> None:
    """Recorded at upload from the magic bytes, so collection does not re-detect."""
    transfer_id = _held(db, blobs, media_type="image/png")
    _plaintext, media_type, _row = _collect(service, transfer_id)
    assert media_type == "image/png"


# -----------------------------------------------------------------------------
# ORDER: the bytes survive until they have been handed over
# -----------------------------------------------------------------------------


def test_collecting_does_not_itself_delete_the_document(service, db, blobs) -> None:
    """The whole reason release is a separate call.

    If collect_document purged, the document would be gone before the response
    reached anyone - and a dropped connection would lose it with no way back
    except a re-upload.
    """
    transfer_id = _held(db, blobs)
    _collect(service, transfer_id)

    row = db.store["transfer_documents"][0]
    assert row["bytes_deleted_at"] is None, "deleted before it was delivered"
    assert row["storage_key_wrapped"] is not None
    assert len(blobs) == 1


def test_releasing_afterwards_destroys_the_key_and_the_object(
    service, db, blobs
) -> None:
    transfer_id = _held(db, blobs)
    _plaintext, _media, row = _collect(service, transfer_id)

    service.release_collected_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(NEW_CO),
        row=row,
        actor_id=ACTOR,
    )

    stored = db.store["transfer_documents"][0]
    assert stored["bytes_deleted_at"]
    assert stored["bytes_delete_reason"] == REASON_COLLECTED
    assert stored["storage_key_wrapped"] is None
    assert stored["collected_at"]
    assert blobs == {}


def test_release_does_not_fill_in_the_receiver_checksum(service, db, blobs) -> None:
    """A checksum we computed from our own bytes would pass trivially.

    The pair means something because two parties measure separately. The
    transfer therefore stays 'delivered' rather than reaching 'confirmed', which
    is the honest state for a collection nobody independently verified.
    """
    transfer_id = _held(db, blobs)
    _p, _m, row = _collect(service, transfer_id)
    service.release_collected_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(NEW_CO),
        row=row,
        actor_id=ACTOR,
    )
    stored = db.store["transfer_documents"][0]
    assert stored["receiver_checksum"] is None
    assert stored["status"] == "delivered"


def test_a_release_failure_does_not_undo_a_successful_collection(
    service, db, blobs, monkeypatch
) -> None:
    """A document that was handed over must not be reported as a failed download.

    The retention sweep finds anything left behind, and applies the same cap.
    """
    import app.services.transfer_service as service_module

    transfer_id = _held(db, blobs)
    _p, _m, row = _collect(service, transfer_id)

    def exploding(*_a, **_k):
        raise RuntimeError("storage unreachable")

    monkeypatch.setattr(service_module, "purge_document", exploding)

    # Must not raise.
    service.release_collected_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(NEW_CO),
        row=row,
        actor_id=ACTOR,
    )


def test_collecting_twice_finds_nothing_the_second_time(service, db, blobs) -> None:
    transfer_id = _held(db, blobs)
    _p, _m, row = _collect(service, transfer_id)
    service.release_collected_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(NEW_CO),
        row=row,
        actor_id=ACTOR,
    )
    with pytest.raises(DocumentNotHeldError):
        _collect(service, transfer_id)


# -----------------------------------------------------------------------------
# Who may collect
# -----------------------------------------------------------------------------


def test_the_releasing_company_cannot_collect(service, db, blobs) -> None:
    """The mirror image of upload: this side sends, it does not receive."""
    transfer_id = _held(db, blobs)
    with pytest.raises(NotATransferPartyError):
        _collect(service, transfer_id, company=OLD_CO)


def test_a_stranger_is_told_the_transfer_does_not_exist(service, db, blobs) -> None:
    from app.core.exceptions import NotFoundError

    transfer_id = _held(db, blobs)
    with pytest.raises(NotFoundError):
        _collect(service, transfer_id, company="99999999-9999-9999-9999-999999999999")


# -----------------------------------------------------------------------------
# Consent still gates reading
# -----------------------------------------------------------------------------


def test_withdrawn_consent_blocks_collection(service, db, blobs) -> None:
    """Withdrawal between upload and collection must stop the handover.

    Those bytes are released by the withdrawal itself; this refuses before
    finding that out, so the refusal is about consent rather than absence.
    """
    transfer_id = _held(db, blobs)
    grant = db.store["consents"][0]
    db.store["consents"].append(
        {
            "id": str(uuid.uuid4()),
            "transfer_id": transfer_id,
            "kind": "withdrawal",
            "supersedes_id": grant["id"],
            "scope_documents": grant["scope_documents"],
            "consent_text_version": "v2.0.0",
            "expires_at": None,
        }
    )
    with pytest.raises(ConsentRequiredError):
        _collect(service, transfer_id)


def test_a_document_outside_the_consented_scope_is_refused(service, db, blobs) -> None:
    transfer_id = _held(db, blobs)
    db.store["consents"][0]["scope_documents"] = ["form_16"]
    with pytest.raises(DocumentScopeError):
        _collect(service, transfer_id)


# -----------------------------------------------------------------------------
# State
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["requested", "consent_pending", "consented", "failed"])
def test_only_an_in_progress_transfer_allows_collection(service, db, blobs, status) -> None:
    transfer_id = _held(db, blobs, status=status)
    with pytest.raises(TransferStateError):
        _collect(service, transfer_id)


def test_a_transfer_with_an_endpoint_does_not_allow_collection(service, db, blobs) -> None:
    """Webhook wins; the platform is not in that data path."""
    transfer_id = _held(db, blobs, endpoint="https://hr.new.example/intake")
    with pytest.raises(TransferStateError):
        _collect(service, transfer_id)


def test_nothing_uploaded_yet_is_not_found(service, db, blobs) -> None:
    transfer_id = _held(db, blobs)
    row = db.store["transfer_documents"][0]
    row["storage_path"] = None
    with pytest.raises(DocumentNotHeldError):
        _collect(service, transfer_id)


# -----------------------------------------------------------------------------
# When the fault is ours
# -----------------------------------------------------------------------------


def test_an_unreadable_blob_is_reported_as_unavailable(service, db, blobs) -> None:
    """Not as a missing document: the row says we hold it, so this is our fault."""
    transfer_id = _held(db, blobs)
    blobs.clear()

    with pytest.raises(Exception) as raised:
        _collect(service, transfer_id)
    assert not isinstance(raised.value, DocumentNotHeldError)


def test_a_ciphertext_that_does_not_authenticate_is_unavailable(
    service, db, blobs
) -> None:
    """Tampering, or a blob swapped between rows.

    Reporting this as 'not found' would hide a storage problem behind a routine
    answer. It needs a human.
    """
    transfer_id = _held(db, blobs)
    path = db.store["transfer_documents"][0]["storage_path"]
    blobs[path] = b"\x00" * 64

    with pytest.raises(DocumentCustodyUnavailableError):
        _collect(service, transfer_id)


def test_a_missing_master_key_is_unavailable_not_missing(
    service, db, blobs, monkeypatch
) -> None:
    transfer_id = _held(db, blobs)
    monkeypatch.setattr(
        document_crypto.settings, "DOCUMENT_ENCRYPTION_KEY", None, raising=False
    )
    with pytest.raises(DocumentCustodyUnavailableError):
        _collect(service, transfer_id)


# -----------------------------------------------------------------------------
# Audit
# -----------------------------------------------------------------------------


def test_collection_and_release_are_both_recorded(service, db, blobs) -> None:
    transfer_id = _held(db, blobs)
    _p, _m, row = _collect(service, transfer_id)
    service.release_collected_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(NEW_CO),
        row=row,
        actor_id=ACTOR,
    )

    actions = [e["action"] for e in db.store["audit_log"]]
    assert "transfer.document_collected" in actions
    assert "transfer.document_purged" in actions
    # Collected before purged: the record should read in the order it happened.
    assert actions.index("transfer.document_collected") < actions.index(
        "transfer.document_purged"
    )


def test_the_audit_entry_carries_no_path_or_content(service, db, blobs) -> None:
    transfer_id = _held(db, blobs)
    _collect(service, transfer_id)
    entry = next(
        e for e in db.store["audit_log"]
        if e["action"] == "transfer.document_collected"
    )
    assert "storage_path" not in entry["metadata"]
    assert "objkey" not in str(entry["metadata"])
