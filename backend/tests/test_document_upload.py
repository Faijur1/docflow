"""Taking a document into custody.

The happy path is the least of it. This endpoint is the first place the platform
holds an employee's actual documents, so what matters is that every way of
getting a byte in here that should not be there is refused - and refused BEFORE
anything is encrypted or stored, because a document accepted in error and
cleaned up afterwards was still accepted.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core import document_crypto
from app.core.document_crypto import decrypt_document, generate_master_key
from app.services.audit_service import AuditService
from app.services.connectors import NullConnector
from app.services.transfer_service import (
    ConsentRequiredError,
    DocumentCustodyUnavailableError,
    DocumentAlreadySentError,
    DocumentCustodyNotPermittedError,
    DocumentScopeError,
    DocumentTooLargeError,
    NotATransferPartyError,
    TransferService,
    TransferStateError,
    UnsupportedDocumentFormatError,
)
from tests.test_transfer import (  # noqa: F401  (fixtures)
    ACTOR,
    NEW_CO,
    OLD_CO,
    StubClient,
    connector,
    db,
)

PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\ntrailer\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64

DOC = "experience_letter"
OTHER_DOC = "form_16"


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _encryption_key(monkeypatch):
    monkeypatch.setattr(
        document_crypto.settings,
        "DOCUMENT_ENCRYPTION_KEY",
        generate_master_key(),
        raising=False,
    )


@pytest.fixture
def stored():
    """Captures blobs instead of writing them, and records deletions."""
    blobs: dict[str, bytes] = {}
    removed: list[str] = []
    return blobs, removed


@pytest.fixture(autouse=True)
def _storage(monkeypatch, stored):
    blobs, removed = stored
    import app.services.transfer_service as service_module

    monkeypatch.setattr(service_module, "store_blob", lambda path, blob: blobs.__setitem__(path, blob))
    monkeypatch.setattr(service_module, "remove_blob", lambda path: removed.append(path))


@pytest.fixture
def service(db: StubClient, connector: NullConnector) -> TransferService:
    return TransferService(db, AuditService(db), connector)


def _ready(
    db: StubClient,
    *,
    scope=(DOC, OTHER_DOC),
    notice_version="v2.0.0",
    endpoint=None,
    status="in_progress",
):
    """A transfer that has been consented and started on the upload route."""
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
            "consent_text_version": notice_version,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
            "supersedes_id": None,
        }
    )
    for doc in scope:
        db.store["transfer_documents"].append(
            {
                "id": str(uuid.uuid4()),
                "transfer_id": transfer_id,
                "document_type": doc,
                "status": "pending",
                "sender_checksum": None,
                "receiver_checksum": None,
                "storage_path": None,
                "bytes_deleted_at": None,
            }
        )
    return transfer_id


def _upload(service, transfer_id, *, blob=PDF, doc=DOC, company=OLD_CO):
    return service.store_uploaded_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(company),
        document_type=doc,
        blob=blob,
        actor_id=ACTOR,
    )


# -----------------------------------------------------------------------------
# It works
# -----------------------------------------------------------------------------


def test_a_consented_document_is_taken_into_custody(service, db, stored) -> None:
    blobs, _ = stored
    transfer_id = _ready(db)

    result = _upload(service, transfer_id)

    assert result["document_type"] == DOC
    assert result["size_bytes"] == len(PDF)
    assert len(result["sender_checksum"]) == 64
    # The 0009 trigger decides this once a sender checksum exists.
    assert result["status"] == "delivered"
    assert len(blobs) == 1


def test_the_stored_blob_is_not_the_document(service, db, stored) -> None:
    blobs, _ = stored
    transfer_id = _ready(db)
    _upload(service, transfer_id)

    (ciphertext,) = blobs.values()
    assert ciphertext != PDF
    assert b"%PDF" not in ciphertext


def test_the_document_can_be_recovered_exactly(service, db, stored) -> None:
    """Custody is pointless if what comes back is not what went in."""
    blobs, _ = stored
    transfer_id = _ready(db)
    _upload(service, transfer_id)

    row = db.store["transfer_documents"][0]
    (ciphertext,) = blobs.values()
    recovered = decrypt_document(
        ciphertext,
        wrapped_key=row["storage_key_wrapped"],
        nonce=row["storage_nonce"],
        transfer_id=transfer_id,
        document_type=DOC,
    )
    assert recovered == PDF


def test_the_row_records_custody_and_the_sender_report(service, db) -> None:
    transfer_id = _ready(db)
    result = _upload(service, transfer_id)
    row = db.store["transfer_documents"][0]

    assert row["storage_path"]
    assert row["storage_key_wrapped"]
    assert row["storage_nonce"]
    assert row["storage_bytes"] == len(PDF)
    assert row["sender_checksum"] == result["sender_checksum"]
    assert row["sender_size_bytes"] == len(PDF)
    assert row["sent_at"] and row["uploaded_at"]
    assert row["uploaded_by"] == str(ACTOR)


def test_the_path_never_contains_a_filename_or_the_employee(service, db) -> None:
    transfer_id = _ready(db)
    _upload(service, transfer_id)
    path = db.store["transfer_documents"][0]["storage_path"]
    assert transfer_id in path and DOC in path
    assert ".pdf" not in path.lower()


@pytest.mark.parametrize("blob", [PDF, PNG, JPEG])
def test_every_accepted_format_is_accepted(service, db, blob) -> None:
    transfer_id = _ready(db)
    assert _upload(service, transfer_id, blob=blob)["size_bytes"] == len(blob)


def test_the_response_says_what_is_still_outstanding(service, db) -> None:
    transfer_id = _ready(db)
    result = _upload(service, transfer_id)
    assert result["awaiting_upload"] == [OTHER_DOC]

    final = _upload(service, transfer_id, doc=OTHER_DOC)
    assert final["awaiting_upload"] == []


def test_an_audit_entry_is_written_without_content(service, db) -> None:
    transfer_id = _ready(db)
    _upload(service, transfer_id)

    entries = [
        e for e in db.store["audit_log"]
        if e["action"] == "transfer.document_uploaded"
    ]
    assert len(entries) == 1
    metadata = entries[0]["metadata"]
    assert metadata["document_type"] == DOC
    assert metadata["size_bytes"] == len(PDF)
    # An object key in a record both companies can read is a value that escapes.
    assert "storage_path" not in metadata
    assert "checksum" not in str(metadata)


# -----------------------------------------------------------------------------
# Who may send
# -----------------------------------------------------------------------------


def test_the_receiving_company_cannot_upload(service, db) -> None:
    transfer_id = _ready(db)
    with pytest.raises(NotATransferPartyError):
        _upload(service, transfer_id, company=NEW_CO)


def test_a_stranger_is_told_the_transfer_does_not_exist(service, db) -> None:
    """404, not 403 - a refusal that confirms existence is a disclosure."""
    from app.core.exceptions import NotFoundError

    transfer_id = _ready(db)
    with pytest.raises(NotFoundError):
        _upload(service, transfer_id, company="99999999-9999-9999-9999-999999999999")


# -----------------------------------------------------------------------------
# The custody gate
# -----------------------------------------------------------------------------


def test_consent_given_under_v1_0_0_refuses_custody(service, db, stored) -> None:
    """The reason Piece 1 exists.

    v1.0.0 told the employee "We do not store the contents of your documents".
    No setting can open this route for that transfer.
    """
    blobs, _ = stored
    transfer_id = _ready(db, notice_version="v1.0.0")

    with pytest.raises(DocumentCustodyNotPermittedError):
        _upload(service, transfer_id)

    assert blobs == {}, "bytes were stored despite the consent forbidding it"


def test_an_unrecognised_notice_version_fails_closed(service, db) -> None:
    transfer_id = _ready(db, notice_version="v0.9.0")
    with pytest.raises(DocumentCustodyNotPermittedError):
        _upload(service, transfer_id)


def test_no_consent_means_no_upload(service, db) -> None:
    transfer_id = _ready(db)
    db.store["consents"].clear()
    with pytest.raises(ConsentRequiredError):
        _upload(service, transfer_id)


def test_a_withdrawn_consent_blocks_upload(service, db) -> None:
    transfer_id = _ready(db)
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
        _upload(service, transfer_id)


def test_a_document_outside_the_consented_scope_is_refused(service, db, stored) -> None:
    """The employee approved one document; the other must not travel."""
    blobs, _ = stored
    transfer_id = _ready(db, scope=(DOC,))
    db.store["transfer_documents"].append(
        {
            "id": str(uuid.uuid4()),
            "transfer_id": transfer_id,
            "document_type": OTHER_DOC,
            "status": "pending",
            "sender_checksum": None,
            "storage_path": None,
            "bytes_deleted_at": None,
        }
    )

    with pytest.raises(DocumentScopeError):
        _upload(service, transfer_id, doc=OTHER_DOC)
    assert blobs == {}


# -----------------------------------------------------------------------------
# State
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["requested", "consent_pending", "consented", "completed"])
def test_only_an_in_progress_transfer_accepts_documents(service, db, status) -> None:
    transfer_id = _ready(db, status=status)
    with pytest.raises(TransferStateError):
        _upload(service, transfer_id)


def test_a_transfer_with_an_endpoint_does_not_accept_uploads(service, db) -> None:
    """Webhook always wins; the platform stays out of that data path."""
    transfer_id = _ready(db, endpoint="https://hr.new.example/intake")
    with pytest.raises(TransferStateError):
        _upload(service, transfer_id)


def test_a_document_cannot_be_sent_twice(service, db) -> None:
    """A sender report is final, and so is the document it describes."""
    transfer_id = _ready(db)
    _upload(service, transfer_id)
    with pytest.raises(DocumentAlreadySentError):
        _upload(service, transfer_id, blob=PNG)


# -----------------------------------------------------------------------------
# What the bytes are
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blob",
    [
        b"MZ\x90\x00" + b"\x00" * 32,        # a Windows executable
        b"PK\x03\x04" + b"\x00" * 32,        # a zip / office document
        b"<html><body>hi</body></html>",     # markup
        b"just some text",
        b"\x00" * 64,
    ],
)
def test_a_file_that_is_not_an_accepted_format_is_refused(service, db, blob, stored) -> None:
    """Decided by content, not by a name or a Content-Type the caller chose."""
    blobs, _ = stored
    transfer_id = _ready(db)
    with pytest.raises(UnsupportedDocumentFormatError):
        _upload(service, transfer_id, blob=blob)
    assert blobs == {}


def test_an_empty_file_is_refused(service, db) -> None:
    transfer_id = _ready(db)
    with pytest.raises(UnsupportedDocumentFormatError):
        _upload(service, transfer_id, blob=b"")


def test_a_document_over_the_limit_is_refused(service, db, monkeypatch, stored) -> None:
    blobs, _ = stored
    import app.services.transfer_service as service_module

    monkeypatch.setattr(service_module.settings, "UPLOAD_MAX_BYTES", 1024, raising=False)
    transfer_id = _ready(db)

    with pytest.raises(DocumentTooLargeError):
        _upload(service, transfer_id, blob=PDF + b"\x00" * 2048)
    assert blobs == {}


# -----------------------------------------------------------------------------
# Failure handling
# -----------------------------------------------------------------------------


def test_a_failed_row_update_removes_the_orphaned_blob(
    service, db, monkeypatch, stored
) -> None:
    """A stored document no row references is one no sweep will ever find."""
    blobs, removed = stored
    transfer_id = _ready(db)

    original = db.table

    def exploding(name: str):
        query = original(name)
        if name == "transfer_documents":
            real_update = query.update

            def boom(payload):
                if "storage_path" in payload:
                    raise RuntimeError("write failed")
                return real_update(payload)

            query.update = boom
        return query

    monkeypatch.setattr(db, "table", exploding)

    with pytest.raises(RuntimeError):
        _upload(service, transfer_id)

    assert removed, "the orphaned blob was left in storage"


# -----------------------------------------------------------------------------
# When the fault is ours
# -----------------------------------------------------------------------------
# A live upload once returned 500 "An internal error occurred." because the
# master key was unset. The request was correct in every respect, and the error
# told the company nothing - inviting them to retry with a different file, or to
# conclude their document was the problem.


def test_a_missing_master_key_is_a_stated_unavailability(
    service, db, monkeypatch, stored
) -> None:
    blobs, _ = stored
    monkeypatch.setattr(
        document_crypto.settings, "DOCUMENT_ENCRYPTION_KEY", None, raising=False
    )
    transfer_id = _ready(db)

    with pytest.raises(DocumentCustodyUnavailableError) as refused:
        _upload(service, transfer_id)

    assert refused.value.status_code == 503, (
        "500 is indistinguishable from a crash; 503 says the request was fine"
    )
    # The operator's sentence stays in the log, not in the response.
    assert "DOCUMENT_ENCRYPTION_KEY" not in str(refused.value)
    assert blobs == {}


def test_a_malformed_master_key_is_the_same_answer(
    service, db, monkeypatch
) -> None:
    monkeypatch.setattr(
        document_crypto.settings,
        "DOCUMENT_ENCRYPTION_KEY",
        "this is not base64",
        raising=False,
    )
    transfer_id = _ready(db)
    with pytest.raises(DocumentCustodyUnavailableError):
        _upload(service, transfer_id)


def test_a_storage_failure_is_reported_as_unavailable_and_leaves_nothing(
    service, db, monkeypatch, stored
) -> None:
    """A half-written object nothing references is one no sweep will find."""
    import app.services.transfer_service as service_module
    from app.core.document_storage import DocumentStorageError

    _, removed = stored

    def failing_store(path, blob):
        raise DocumentStorageError("bucket unreachable")

    monkeypatch.setattr(service_module, "store_blob", failing_store)
    transfer_id = _ready(db)

    with pytest.raises(DocumentCustodyUnavailableError):
        _upload(service, transfer_id)

    assert removed, "a possibly-partial object was left behind"
    row = db.store["transfer_documents"][0]
    assert row["storage_path"] is None
    assert row["status"] == "pending", "the document was marked sent despite failing"


def test_a_custody_failure_does_not_consume_the_document_slot(
    service, db, monkeypatch, stored
) -> None:
    """The company must be able to retry once the fault is fixed."""
    monkeypatch.setattr(
        document_crypto.settings, "DOCUMENT_ENCRYPTION_KEY", None, raising=False
    )
    transfer_id = _ready(db)
    with pytest.raises(DocumentCustodyUnavailableError):
        _upload(service, transfer_id)

    # Key restored, same upload, no leftover state in the way.
    monkeypatch.setattr(
        document_crypto.settings,
        "DOCUMENT_ENCRYPTION_KEY",
        generate_master_key(),
        raising=False,
    )
    assert _upload(service, transfer_id)["status"] == "delivered"
