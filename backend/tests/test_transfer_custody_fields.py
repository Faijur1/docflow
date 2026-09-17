"""What a transfer response says about documents held in custody.

Two separate concerns here, and they pull in opposite directions.

The interface needs enough to work: whether there is a file to collect, what
kind it is, and when it was picked up. Without that the sender cannot tell an
upload already happened and the receiver gets a download button that 404s.

The row behind it must not leak. It carries the wrapped data key, the storage
path and the nonce, and a transfer response is readable by BOTH parties - so
"the schema drops it" is not good enough on its own. These tests assert the
absence directly, and against the real values rather than against field names.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.schemas.transfer import TransferDocumentPublic, TransferPublic
from tests.test_document_collection import (  # noqa: F401
    DOC,
    _collect,
    _held,
    blobs,
    service,
)
from tests.test_transfer import (  # noqa: F401
    ACTOR,
    NEW_CO,
    OLD_CO,
    StubClient,
    connector,
    db,
)


def _seed_parties(db: StubClient, transfer_id: str) -> None:
    """get_transfer resolves the employee and both company names."""
    transfer = next(t for t in db.store["transfers"] if t["id"] == transfer_id)
    # _held seeds what the custody flow needs; the response model also requires
    # the request timestamp.
    transfer.setdefault("requested_at", transfer["created_at"])
    db.store["employees_ref"].append(
        {
            "id": transfer["employee_ref_id"],
            "full_name": "A Person",
            "employee_code": None,
            "employment_start": None,
            "employment_end": None,
        }
    )
    for company_id, name in ((OLD_CO, "Old Co"), (NEW_CO, "New Co")):
        if not any(c["id"] == company_id for c in db.store["companies"]):
            db.store["companies"].append(
                {"id": company_id, "legal_name": name, "status": "verified"}
            )


def _document(service, db, transfer_id, *, company=OLD_CO) -> dict:
    _seed_parties(db, transfer_id)
    transfer = service.get_transfer(
        transfer_id=uuid.UUID(transfer_id), company_id=uuid.UUID(company)
    )
    return transfer["documents"][0]


# -----------------------------------------------------------------------------
# What the interface needs
# -----------------------------------------------------------------------------


def test_held_document_reports_custody(service, db, blobs):
    doc = _document(service, db, _held(db, blobs))

    assert doc["in_custody"] is True
    assert doc["media_type"] == "application/pdf"
    assert doc["collected_at"] is None


def test_collection_clears_custody_and_records_the_handover(service, db, blobs):
    transfer_id = _held(db, blobs)
    _, _, row = _collect(service, transfer_id)
    service.release_collected_document(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(NEW_CO),
        row=row,
        actor_id=ACTOR,
    )

    doc = _document(service, db, transfer_id)

    # The bytes are gone, so there is nothing left to offer a download for.
    assert doc["in_custody"] is False
    # But the handover is on the record, and the SENDER is the one reading it
    # here - that visibility is deliberate.
    assert doc["collected_at"] is not None


def test_a_document_never_uploaded_is_not_in_custody(service, db, blobs):
    transfer_id = _held(db, blobs)
    row = db.store["transfer_documents"][0]
    row["storage_path"] = None
    row["media_type"] = None

    assert _document(service, db, transfer_id)["in_custody"] is False


def test_purged_bytes_are_not_in_custody_despite_a_retained_path(
    service, db, blobs
):
    """A purged row KEEPS its storage path, as a record of where it was.

    So custody cannot be derived from the path alone - the deletion marker has
    to be consulted too. Getting this wrong would offer a download for bytes
    that no longer exist.
    """
    transfer_id = _held(db, blobs)
    row = db.store["transfer_documents"][0]
    row["bytes_deleted_at"] = datetime.now(timezone.utc).isoformat()

    assert row["storage_path"]  # still there, deliberately
    assert _document(service, db, transfer_id)["in_custody"] is False


# -----------------------------------------------------------------------------
# What must not leak
# -----------------------------------------------------------------------------


SECRET_COLUMNS = (
    "storage_key_wrapped",
    "storage_nonce",
    "storage_path",
    "storage_bytes",
    "bytes_deleted_at",
    "bytes_delete_reason",
)


def test_response_omits_every_custody_secret(service, db, blobs):
    doc = _document(service, db, _held(db, blobs))

    for column in SECRET_COLUMNS:
        assert column not in doc, f"{column} reached the response"


def test_the_wrapped_key_value_appears_nowhere_in_the_serialized_transfer(
    service, db, blobs
):
    """Assert on the VALUE, not the field name.

    A field-name check passes if the key is ever copied into a differently
    named field. This is the check that still holds then.
    """
    transfer_id = _held(db, blobs)
    stored = db.store["transfer_documents"][0]
    wrapped, nonce, path = (
        stored["storage_key_wrapped"],
        stored["storage_nonce"],
        stored["storage_path"],
    )
    _seed_parties(db, transfer_id)

    payload = TransferPublic.model_validate(
        service.get_transfer(
            transfer_id=uuid.UUID(transfer_id), company_id=uuid.UUID(OLD_CO)
        )
    ).model_dump_json()

    assert wrapped not in payload
    assert nonce not in payload
    assert path not in payload


def test_schema_refuses_an_unexpected_field(service, db, blobs):
    """extra="forbid" is the regression guard for a widened query.

    If someone restores select("*"), the secret columns arrive as extras. This
    turns that into a failing test rather than a quiet pass that depends on
    pydantic's default being "ignore".
    """
    with pytest.raises(ValidationError):
        TransferDocumentPublic(
            document_type=DOC,
            status="delivered",
            storage_key_wrapped="a-real-wrapped-key",
        )


def test_select_star_would_now_fail_loudly(service, db, blobs):
    """The specific regression: the raw row must not validate as a response."""
    _held(db, blobs)
    raw = db.store["transfer_documents"][0]

    with pytest.raises(ValidationError):
        TransferDocumentPublic.model_validate(raw)


def test_json_response_carries_the_new_fields(service, db, blobs):
    """The fields must survive serialization, not just exist on the dict."""
    transfer_id = _held(db, blobs)
    _seed_parties(db, transfer_id)

    payload = json.loads(
        TransferPublic.model_validate(
            service.get_transfer(
                transfer_id=uuid.UUID(transfer_id), company_id=uuid.UUID(NEW_CO)
            )
        ).model_dump_json()
    )

    doc = payload["documents"][0]
    assert doc["in_custody"] is True
    assert doc["media_type"] == "application/pdf"
    assert doc["collected_at"] is None


# -----------------------------------------------------------------------------
# Which way the transfer is fulfilled
# -----------------------------------------------------------------------------


def test_upload_transfer_reports_upload_fulfilment(service, db, blobs):
    transfer_id = _held(db, blobs)
    _seed_parties(db, transfer_id)

    transfer = service.get_transfer(
        transfer_id=uuid.UUID(transfer_id), company_id=uuid.UUID(OLD_CO)
    )
    assert transfer["fulfilment"] == "upload"


def test_endpoint_transfer_reports_webhook_fulfilment(service, db, blobs):
    """Webhook always wins, and the interface has to be able to tell.

    Offering an upload control on a webhook transfer would be a control that
    always fails: the API refuses custody on that path outright.
    """
    transfer_id = _held(db, blobs, endpoint="https://receiver.example/hook")
    _seed_parties(db, transfer_id)

    transfer = service.get_transfer(
        transfer_id=uuid.UUID(transfer_id), company_id=uuid.UUID(OLD_CO)
    )
    assert transfer["fulfilment"] == "webhook"


def test_the_endpoint_url_is_never_in_the_response(service, db, blobs):
    """Which WAY a transfer is fulfilled is both parties' business.

    WHERE the receiving company's endpoint lives is not. The derived field
    exists so the interface never needs the URL to work this out.
    """
    endpoint = "https://receiver.example/secret-hook-path"
    transfer_id = _held(db, blobs, endpoint=endpoint)
    _seed_parties(db, transfer_id)

    payload = TransferPublic.model_validate(
        service.get_transfer(
            transfer_id=uuid.UUID(transfer_id), company_id=uuid.UUID(NEW_CO)
        )
    ).model_dump_json()

    assert endpoint not in payload
    assert "secret-hook-path" not in payload
