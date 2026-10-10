"""Persisting a manifest's outcome and creating one transfer per row.

The property this file exists to hold down is that **a re-upload is safe**.
The platform cannot resume a half-finished batch on its own, because the batch
tables hold no personal data and continuing would require having kept the
manifest. So resuming is the operator uploading the same file again, and the
whole thing rests on two pieces of idempotency:

  * the batch is found by the hash of the bytes, so the same file does not
    create a second batch;
  * each row carries "<batch_id>:<row_number>", so a row already created
    returns its existing transfer rather than a duplicate.

If either fails, a re-upload doubles somebody's transfers and eventually their
consent emails.
"""

from __future__ import annotations

import uuid

import pytest

from app.services.audit_service import AuditService
from app.services.batch_manifest import parse_manifest
from app.services.batch_service import BatchService, _code_for
from app.services.transfer_service import (
    CompanyNotEligibleError,
    TransferService,
)
from tests.test_transfer import (  # noqa: F401
    ACTOR,
    NEW_CO,
    OLD_CO,
    StubClient,
    connector,
    db,
)

HEADER = "employee_full_name,employee_email,from_company_id,requested_documents"


@pytest.fixture
def transfers(db: StubClient, connector) -> TransferService:
    return TransferService(db, AuditService(db), connector)


@pytest.fixture
def service(db: StubClient, transfers: TransferService) -> BatchService:
    return BatchService(db, AuditService(db), transfers)


@pytest.fixture(autouse=True)
def _companies(db: StubClient) -> None:
    """Both parties verified, which create_transfer requires of each."""
    for company_id, name in ((OLD_CO, "Old Co"), (NEW_CO, "New Co")):
        db.store["companies"].append(
            {"id": company_id, "legal_name": name, "status": "verified"}
        )


def manifest(*lines: str) -> bytes:
    return ("\n".join([HEADER, *lines]) + "\n").encode()


def row(email: str = "asha@example.com", company: str = OLD_CO,
        documents: str = "salary_slip") -> str:
    return f"Asha Menon,{email},{company},{documents}"


def run(service: BatchService, raw: bytes) -> dict:
    """Upload and process, the way the endpoint will."""
    parsed = parse_manifest(raw, receiving_company_id=uuid.UUID(NEW_CO))
    batch = service.create_or_resume(
        parsed=parsed, company_id=uuid.UUID(NEW_CO), actor_id=ACTOR
    )
    return service.process(
        batch=batch,
        parsed=parsed,
        company_id=uuid.UUID(NEW_CO),
        actor_id=ACTOR,
    )


# -----------------------------------------------------------------------------
# The ordinary case
# -----------------------------------------------------------------------------


def test_every_valid_row_becomes_a_transfer(service, db) -> None:
    batch = run(service, manifest(row(), row(email="ravi@example.com")))

    assert batch["status"] == "completed"
    assert batch["created_count"] == 2
    assert batch["failed_count"] == 0
    assert len(db.store["transfers"]) == 2


def test_the_caller_is_always_the_receiving_company(service, db) -> None:
    """The direction model is untouched: bulk cannot deliver to someone else."""
    run(service, manifest(row()))

    transfer = db.store["transfers"][0]
    assert transfer["to_company_id"] == NEW_CO
    assert transfer["from_company_id"] == OLD_CO


def test_rows_rejected_at_validation_are_persisted_as_failed(service, db) -> None:
    """They are an outcome, not work to do, so the counts are honest at once."""
    batch = run(service, manifest(row(), row(email="not-an-address")))

    assert batch["status"] == "partially_failed"
    assert batch["created_count"] == 1
    assert batch["failed_count"] == 1

    failed = [r for r in db.store["transfer_batch_rows"] if r["status"] == "failed"]
    assert failed[0]["error_code"] == "invalid_row"


def test_a_file_where_everything_fails_is_a_failed_batch(service) -> None:
    batch = run(service, manifest(row(email="bad"), row(email="also-bad")))

    assert batch["status"] == "failed"
    assert batch["created_count"] == 0


def test_a_refused_row_does_not_stop_the_others(service, db) -> None:
    """One counterparty being unverified must not cost the rest of the file."""
    unverified = str(uuid.uuid4())
    db.store["companies"].append(
        {"id": unverified, "legal_name": "Pending Co", "status": "pending_verification"}
    )

    batch = run(
        service,
        manifest(row(), row(email="ravi@example.com", company=unverified)),
    )

    assert batch["created_count"] == 1
    assert batch["failed_count"] == 1
    refused = [r for r in db.store["transfer_batch_rows"] if r["status"] == "failed"][0]
    assert refused["error_code"] == "company_not_eligible"


# -----------------------------------------------------------------------------
# Re-upload, which is what "resume" means here
# -----------------------------------------------------------------------------


def test_re_uploading_the_same_file_creates_nothing_further(service, db) -> None:
    raw = manifest(row(), row(email="ravi@example.com"))

    first = run(service, raw)
    second = run(service, raw)

    assert first["id"] == second["id"], "the same file must find the same batch"
    assert len(db.store["transfers"]) == 2, "a re-upload must not duplicate"
    assert len(db.store["transfer_batches"]) == 1


def test_an_interrupted_batch_is_finished_by_re_uploading(service, db) -> None:
    """The case this design exists for: the instance went away mid-run.

    Rows already created stay created; rows still pending are picked up. The
    operator supplies the manifest again because we deliberately did not keep
    it.
    """
    raw = manifest(row(), row(email="ravi@example.com"), row(email="sara@example.com"))
    parsed = parse_manifest(raw, receiving_company_id=uuid.UUID(NEW_CO))
    batch = service.create_or_resume(
        parsed=parsed, company_id=uuid.UUID(NEW_CO), actor_id=ACTOR
    )

    # Process one row, then stop as though the process had been recycled.
    service._process_row(
        batch_id=batch["id"],
        row_number=parsed.rows[0].row_number,
        payload=parsed.rows[0].payload,
        company_id=uuid.UUID(NEW_CO),
        actor_type="company_user",
        actor_id=ACTOR,
        request_id=None,
    )
    assert len(db.store["transfers"]) == 1

    finished = run(service, raw)

    assert finished["status"] == "completed"
    assert finished["created_count"] == 3
    assert len(db.store["transfers"]) == 3, "the first row must not be created twice"


def test_each_row_carries_its_own_idempotency_key(service, db) -> None:
    """What makes the re-upload safe, asserted directly.

    Without a distinct key per row, a resumed batch would either duplicate
    every row or collapse them all onto one transfer.
    """
    run(service, manifest(row(), row(email="ravi@example.com")))

    keys = sorted(t["idempotency_key"] for t in db.store["transfers"])
    batch_id = db.store["transfer_batches"][0]["id"]
    assert keys == [f"{batch_id}:2", f"{batch_id}:3"]


def test_a_crash_between_creating_and_recording_does_not_duplicate(
    service, db
) -> None:
    """The only window the idempotency key actually protects.

    On an ordinary re-upload a created row is skipped because its STATUS says
    created, and the key is never consulted. The key earns its place in one
    case: create_transfer succeeded and the process died before the row could
    be marked, leaving a row that says pending for a transfer that exists.
    Without the key, re-uploading creates a second transfer for that employee
    and eventually sends them a second consent request.

    Sabotaging the key does not fail the other re-upload tests, so this is
    written separately rather than assumed covered. The post-crash state is
    constructed directly, which is what a lost process leaves behind.
    """
    raw = manifest(row(), row(email="ravi@example.com"))
    parsed = parse_manifest(raw, receiving_company_id=uuid.UUID(NEW_CO))
    batch = service.create_or_resume(
        parsed=parsed, company_id=uuid.UUID(NEW_CO), actor_id=ACTOR
    )

    service._process_row(
        batch_id=batch["id"],
        row_number=parsed.rows[0].row_number,
        payload=parsed.rows[0].payload,
        company_id=uuid.UUID(NEW_CO),
        actor_type="company_user",
        actor_id=ACTOR,
        request_id=None,
    )
    assert len(db.store["transfers"]) == 1

    # The transfer exists; the row never learned about it.
    stranded = next(
        r for r in db.store["transfer_batch_rows"]
        if r["row_number"] == parsed.rows[0].row_number
    )
    stranded["status"] = "pending"
    stranded["transfer_id"] = None

    finished = run(service, raw)

    assert finished["status"] == "completed"
    assert len(db.store["transfers"]) == 2, (
        "the transfer created before the crash must not be created again"
    )


def test_a_different_file_is_a_different_batch(service, db) -> None:
    run(service, manifest(row()))
    run(service, manifest(row(email="ravi@example.com")))

    assert len(db.store["transfer_batches"]) == 2


def test_a_completed_batch_is_left_alone(service, db) -> None:
    raw = manifest(row())
    run(service, raw)
    before = len(db.store["transfers"])

    parsed = parse_manifest(raw, receiving_company_id=uuid.UUID(NEW_CO))
    batch = service.create_or_resume(
        parsed=parsed, company_id=uuid.UUID(NEW_CO), actor_id=ACTOR
    )
    again = service.process(
        batch=batch, parsed=parsed, company_id=uuid.UUID(NEW_CO), actor_id=ACTOR
    )

    assert again["status"] == "completed"
    assert len(db.store["transfers"]) == before


def test_a_row_missing_from_the_re_uploaded_file_is_failed_not_guessed(
    service, db
) -> None:
    """A partially matching file is not the same manifest.

    Continuing would mix two files together and create a transfer the operator
    never listed on this batch.
    """
    parsed = parse_manifest(
        manifest(row(), row(email="ravi@example.com")),
        receiving_company_id=uuid.UUID(NEW_CO),
    )
    batch = service.create_or_resume(
        parsed=parsed, company_id=uuid.UUID(NEW_CO), actor_id=ACTOR
    )

    # Same batch, but the operator supplies a file missing the second line.
    shorter = parse_manifest(manifest(row()), receiving_company_id=uuid.UUID(NEW_CO))
    finished = service.process(
        batch=batch, parsed=shorter, company_id=uuid.UUID(NEW_CO), actor_id=ACTOR
    )

    assert finished["status"] == "partially_failed"
    missing = [
        r for r in db.store["transfer_batch_rows"]
        if r["error_code"] == "row_missing_on_resume"
    ]
    assert len(missing) == 1


# -----------------------------------------------------------------------------
# Failures are recorded, never raised
# -----------------------------------------------------------------------------


def test_an_unexpected_failure_fails_one_row_not_the_batch(
    service, db, monkeypatch
) -> None:
    """A batch is a set of independent rows.

    Something nobody anticipated must cost one row, and the detail belongs in
    the log rather than in a column that is read by a person.
    """
    calls = {"n": 0}
    original = service._transfers.create_transfer

    def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("connection reset by peer")
        return original(**kwargs)

    monkeypatch.setattr(service._transfers, "create_transfer", flaky)

    batch = run(service, manifest(row(), row(email="ravi@example.com")))

    assert batch["status"] == "partially_failed"
    failed = [r for r in db.store["transfer_batch_rows"] if r["status"] == "failed"][0]
    assert failed["error_code"] == "unexpected_error"
    assert "connection reset" not in (failed["error_detail"] or "")


def test_error_codes_are_derived_from_the_exception(service) -> None:
    """A new refusal in create_transfer arrives with a usable code rather than
    falling into a generic bucket."""
    assert _code_for(CompanyNotEligibleError()) == "company_not_eligible"


def test_nothing_personal_reaches_the_batch_rows(service, db) -> None:
    """The schema is built not to hold it; this asserts the service agrees."""
    run(service, manifest(row(email="asha.private@example.com", documents="nope")))

    stored_rows = db.store["transfer_batch_rows"]
    assert stored_rows, "the batch must have persisted rows to check"

    for stored in stored_rows:
        blob = repr(stored)
        assert "asha.private" not in blob
        assert "Asha" not in blob


# -----------------------------------------------------------------------------
# Scoping
# -----------------------------------------------------------------------------


def test_another_company_cannot_read_the_batch(service, db) -> None:
    from app.core.exceptions import NotFoundError

    run(service, manifest(row()))
    batch_id = uuid.UUID(db.store["transfer_batches"][0]["id"])

    with pytest.raises(NotFoundError):
        service.get_batch(batch_id=batch_id, company_id=uuid.uuid4())


def test_the_owner_sees_rows_with_their_outcomes(service, db) -> None:
    run(service, manifest(row(), row(email="bad")))
    batch_id = uuid.UUID(db.store["transfer_batches"][0]["id"])

    batch = service.get_batch(batch_id=batch_id, company_id=uuid.UUID(NEW_CO))

    assert len(batch["rows"]) == 2
    assert {r["status"] for r in batch["rows"]} == {"created", "failed"}
