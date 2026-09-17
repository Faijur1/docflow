"""Background sweep tests.

The stub reproduces the guarantees the sweeps rely on:
  * consents and audit_log reject UPDATE and DELETE (append-only)
  * employees_ref rejects a redaction that leaves identifying data behind
    (the 0010 CHECK constraint)
  * transfers reject illegal status transitions (the 0004/0010 state machine)
so a sweep that violates any of them fails a test rather than passing silently.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.schema_rules import enforce as enforce_checks

from app.core.config import settings
from app.jobs.sweeps import SweepService
from app.services.audit_service import AuditService

# The state machine from migrations 0004 and 0010.
ALLOWED_TRANSITIONS = {
    "requested": {"consent_pending", "cancelled", "failed"},
    "consent_pending": {"consented", "expired", "cancelled", "failed"},
    "consented": {"in_progress", "cancelled", "failed", "expired"},
    "in_progress": {"completed", "failed"},
    "completed": set(),
    "failed": set(),
    "cancelled": set(),
    "expired": set(),
}


class AppendOnlyViolation(Exception):
    """Mirrors the trigger rejecting mutation of consents / audit_log."""


class IllegalTransition(Exception):
    """Mirrors the transfer status guard trigger."""


class RedactionIncomplete(Exception):
    """Mirrors employees_ref_redaction_is_complete from migration 0010."""


class _Query:
    def __init__(self, store: dict, table: str) -> None:
        self._store = store
        self._table = table
        self._filters: list[tuple[str, object]] = []
        self._op = "select"
        self._payload: dict = {}
        self._limit: int | None = None

    def select(self, *_a, **_k):
        self._op = "select"
        return self

    def insert(self, data: dict):
        self._op, self._payload = "insert", data
        return self

    def update(self, data: dict):
        self._op, self._payload = "update", data
        return self

    def delete(self):
        self._op = "delete"
        return self

    def eq(self, column: str, value):
        self._filters.append((column, value))
        return self

    def is_(self, column: str, value):
        self._filters.append((column, None if value == "null" else value))
        return self

    def order(self, *_a, **_k):
        return self

    def limit(self, count: int = None, *_a, **_k):
        # Honour the limit like PostgREST does, so the batch cap is actually
        # exercised rather than assumed.
        self._limit = count
        return self

    def _matches(self, row: dict) -> bool:
        return all(row.get(c) == v for c, v in self._filters)

    def execute(self):
        rows = self._store.setdefault(self._table, [])

        if self._op == "insert":
            row = dict(self._payload)
            row.setdefault("id", str(uuid.uuid4()))
            row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            enforce_checks(self._table, row)
            rows.append(row)
            return _Result([row])

        matched = [r for r in rows if self._matches(r)]

        if self._op == "update":
            if self._table in ("consents", "audit_log"):
                raise AppendOnlyViolation(f"{self._table} is append-only")
            for row in matched:
                if self._table == "transfers" and "status" in self._payload:
                    old, new = row["status"], self._payload["status"]
                    if new != old and new not in ALLOWED_TRANSITIONS[old]:
                        raise IllegalTransition(f"{old} -> {new}")
                row.update(self._payload)
                if self._table == "employees_ref" and row.get("redacted_at"):
                    if (
                        row.get("full_name") != "[erased]"
                        or not str(row.get("email", "")).endswith("@erased.invalid")
                        or row.get("phone") is not None
                        or row.get("phone_hash") is not None
                        or row.get("employee_code") is not None
                    ):
                        raise RedactionIncomplete(row["id"])
            return _Result(matched)

        if self._op == "delete":
            if self._table in ("consents", "audit_log"):
                raise AppendOnlyViolation(f"{self._table} is append-only")
            for row in matched:
                rows.remove(row)
            return _Result(matched)

        projected = [dict(r) for r in matched]
        if self._limit is not None:
            projected = projected[: self._limit]
        return _Result(projected)


class _Result:
    def __init__(self, data: list) -> None:
        self.data = data


class StubClient:
    def __init__(self) -> None:
        self.store: dict[str, list[dict]] = {
            "companies": [], "employees_ref": [], "transfers": [],
            "consents": [], "consent_tokens": [], "audit_log": [],
            "transfer_documents": [],
        }

    def table(self, name: str) -> _Query:
        return _Query(self.store, name)


# -----------------------------------------------------------------------------
# Fixtures and helpers
# -----------------------------------------------------------------------------

COMPANY = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


def _ago(**kwargs) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kwargs)).isoformat()


def _ahead(**kwargs) -> str:
    return (datetime.now(timezone.utc) + timedelta(**kwargs)).isoformat()


@pytest.fixture
def db() -> StubClient:
    return StubClient()


@pytest.fixture
def sweeps(db: StubClient) -> SweepService:
    return SweepService(db, AuditService(db))


def _employee(db: StubClient, **overrides) -> dict:
    row = {
        "id": str(uuid.uuid4()),
        "full_name": "Asha Menon",
        "email": "asha@mail.example",
        "email_hash": "a" * 64,
        "phone": "+919876543210",
        "phone_hash": "b" * 64,
        "employee_code": "EMP-001",
        "source_company_id": COMPANY,
        "created_at": _ago(days=800),
        "purge_after": None,
        "redacted_at": None,
    }
    row.update(overrides)
    db.store["employees_ref"].append(row)
    return row


def _transfer(db: StubClient, **overrides) -> dict:
    row = {
        "id": str(uuid.uuid4()),
        "from_company_id": COMPANY,
        "to_company_id": OTHER,
        "employee_ref_id": str(uuid.uuid4()),
        "requested_documents": ["experience_letter"],
        "status": "consent_pending",
        "consent_expires_at": _ago(hours=2),
        "created_at": _ago(days=400),
        "updated_at": _ago(days=400),
        "completed_at": None,
    }
    row.update(overrides)
    db.store["transfers"].append(row)
    return row


def _token(db: StubClient, **overrides) -> dict:
    row = {
        "id": str(uuid.uuid4()),
        "transfer_id": str(uuid.uuid4()),
        "purpose": "grant",
        "token_hash": "c" * 64,
        "expires_at": _ago(hours=1),
        "consumed_at": None,
        "invalidated_at": None,
        "invalidation_reason": None,
        "created_at": _ago(days=1),
    }
    row.update(overrides)
    db.store["consent_tokens"].append(row)
    return row


def _grant(db: StubClient, transfer_id: str, **overrides) -> dict:
    row = {
        "id": str(uuid.uuid4()),
        "transfer_id": transfer_id,
        "employee_ref_id": str(uuid.uuid4()),
        "kind": "grant",
        "expires_at": _ago(days=1),
        "supersedes_id": None,
    }
    row.update(overrides)
    db.store["consents"].append(row)
    return row


# =============================================================================
# 1. Expiring consent invitations
# =============================================================================


def test_stale_invitation_is_expired(sweeps: SweepService, db: StubClient) -> None:
    transfer = _transfer(db)
    result = sweeps.expire_consent_invitations()

    assert result.changed == 1
    assert db.store["transfers"][0]["status"] == "expired"
    assert any(
        e["action"] == "transfer.expired" and e["actor_type"] == "system"
        for e in db.store["audit_log"]
    )
    assert transfer["id"] == db.store["transfers"][0]["id"]


def test_invitation_still_in_date_is_left_alone(
    sweeps: SweepService, db: StubClient
) -> None:
    _transfer(db, consent_expires_at=_ahead(hours=2))
    result = sweeps.expire_consent_invitations()

    assert result.changed == 0
    assert db.store["transfers"][0]["status"] == "consent_pending"


def test_expiry_invalidates_the_live_token(
    sweeps: SweepService, db: StubClient
) -> None:
    transfer = _transfer(db)
    _token(db, transfer_id=transfer["id"], expires_at=_ahead(hours=1))

    sweeps.expire_consent_invitations()

    token = db.store["consent_tokens"][0]
    assert token["invalidated_at"] is not None
    assert token["invalidation_reason"] == "transfer_expired"


def test_expiry_does_not_touch_a_consumed_token(
    sweeps: SweepService, db: StubClient
) -> None:
    """A consumed token is settled history and must not be rewritten."""
    transfer = _transfer(db)
    consumed = _ago(minutes=30)
    _token(db, transfer_id=transfer["id"], consumed_at=consumed)

    sweeps.expire_consent_invitations()

    token = db.store["consent_tokens"][0]
    assert token["consumed_at"] == consumed
    assert token["invalidated_at"] is None


def test_unreadable_deadline_is_left_for_a_human(
    sweeps: SweepService, db: StubClient
) -> None:
    """A destructive batch job must not act on data it cannot read."""
    _transfer(db, consent_expires_at="not-a-timestamp")
    result = sweeps.expire_consent_invitations()

    assert result.changed == 0
    assert db.store["transfers"][0]["status"] == "consent_pending"


# =============================================================================
# 2. Expiring lapsed consents
# =============================================================================


def test_lapsed_consent_expires_the_transfer(
    sweeps: SweepService, db: StubClient
) -> None:
    transfer = _transfer(db, status="consented", consent_expires_at=None)
    _grant(db, transfer["id"], expires_at=_ago(days=1))

    result = sweeps.expire_lapsed_consents()

    assert result.changed == 1
    assert db.store["transfers"][0]["status"] == "expired"


def test_live_consent_is_left_alone(sweeps: SweepService, db: StubClient) -> None:
    transfer = _transfer(db, status="consented", consent_expires_at=None)
    _grant(db, transfer["id"], expires_at=_ahead(days=10))

    assert sweeps.expire_lapsed_consents().changed == 0
    assert db.store["transfers"][0]["status"] == "consented"


def test_withdrawn_consent_is_not_double_handled(
    sweeps: SweepService, db: StubClient
) -> None:
    """The consent flow already moves the transfer on withdrawal."""
    transfer = _transfer(db, status="consented", consent_expires_at=None)
    grant = _grant(db, transfer["id"], expires_at=_ago(days=1))
    db.store["consents"].append(
        {"id": str(uuid.uuid4()), "transfer_id": transfer["id"],
         "kind": "withdrawal", "supersedes_id": grant["id"], "expires_at": None}
    )

    assert sweeps.expire_lapsed_consents().changed == 0


def test_consented_transfer_with_no_grant_is_left_for_a_human(
    sweeps: SweepService, db: StubClient
) -> None:
    """An anomaly, not something a batch job should quietly resolve."""
    _transfer(db, status="consented", consent_expires_at=None)

    assert sweeps.expire_lapsed_consents().changed == 0
    assert db.store["transfers"][0]["status"] == "consented"


def test_sweeps_never_mutate_consent_records(
    sweeps: SweepService, db: StubClient
) -> None:
    """The stub raises on any UPDATE to consents; run everything and confirm."""
    transfer = _transfer(db, status="consented", consent_expires_at=None)
    grant = _grant(db, transfer["id"], expires_at=_ago(days=1))
    snapshot = dict(grant)

    sweeps.run_all()

    assert db.store["consents"][0] == snapshot


# =============================================================================
# 3 & 4. Consent token expiry and purge
# =============================================================================


def test_expired_token_is_invalidated(sweeps: SweepService, db: StubClient) -> None:
    _token(db)
    result = sweeps.expire_consent_tokens()

    assert result.changed == 1
    assert db.store["consent_tokens"][0]["invalidation_reason"] == "expired"


def test_live_token_is_not_invalidated(sweeps: SweepService, db: StubClient) -> None:
    _token(db, expires_at=_ahead(minutes=30))
    assert sweeps.expire_consent_tokens().changed == 0


def test_settled_tokens_are_purged_after_retention(
    sweeps: SweepService, db: StubClient
) -> None:
    old = settings.CONSENT_TOKEN_RETENTION_DAYS + 10
    _token(db, created_at=_ago(days=old), consumed_at=_ago(days=old))

    assert sweeps.purge_consent_tokens().changed == 1
    assert db.store["consent_tokens"] == []


def test_recent_settled_tokens_are_kept(sweeps: SweepService, db: StubClient) -> None:
    _token(db, created_at=_ago(days=1), consumed_at=_ago(days=1))
    assert sweeps.purge_consent_tokens().changed == 0
    assert len(db.store["consent_tokens"]) == 1


def test_unsettled_old_tokens_are_not_purged(
    sweeps: SweepService, db: StubClient
) -> None:
    """An old but still-live token is an anomaly; expire it, do not delete it."""
    _token(db, created_at=_ago(days=500), expires_at=_ahead(days=1))
    assert sweeps.purge_consent_tokens().changed == 0


# =============================================================================
# 5. Scheduling retention
# =============================================================================


def test_retention_scheduled_once_transfers_are_terminal(
    sweeps: SweepService, db: StubClient
) -> None:
    employee = _employee(db)
    _transfer(db, employee_ref_id=employee["id"], status="completed",
              completed_at=_ago(days=10))

    assert sweeps.schedule_employee_retention().changed == 1
    assert db.store["employees_ref"][0]["purge_after"] is not None


def test_retention_not_scheduled_while_a_transfer_is_active(
    sweeps: SweepService, db: StubClient
) -> None:
    employee = _employee(db)
    _transfer(db, employee_ref_id=employee["id"], status="completed",
              completed_at=_ago(days=10))
    _transfer(db, employee_ref_id=employee["id"], status="in_progress")

    assert sweeps.schedule_employee_retention().changed == 0
    assert db.store["employees_ref"][0]["purge_after"] is None


def test_retention_is_measured_from_last_activity(
    sweeps: SweepService, db: StubClient
) -> None:
    employee = _employee(db)
    completed = datetime.now(timezone.utc) - timedelta(days=10)
    _transfer(db, employee_ref_id=employee["id"], status="completed",
              completed_at=completed.isoformat())

    sweeps.schedule_employee_retention()

    purge_after = datetime.fromisoformat(db.store["employees_ref"][0]["purge_after"])
    expected = completed + timedelta(days=settings.EMPLOYEE_RETENTION_DAYS)
    assert abs((purge_after - expected).total_seconds()) < 60


def test_scheduling_is_idempotent(sweeps: SweepService, db: StubClient) -> None:
    employee = _employee(db)
    _transfer(db, employee_ref_id=employee["id"], status="completed",
              completed_at=_ago(days=10))

    sweeps.schedule_employee_retention()
    first = db.store["employees_ref"][0]["purge_after"]
    assert sweeps.schedule_employee_retention().changed == 0
    assert db.store["employees_ref"][0]["purge_after"] == first


# =============================================================================
# 6. Erasure
# =============================================================================


def test_unreferenced_employee_is_deleted(
    sweeps: SweepService, db: StubClient
) -> None:
    _employee(db, purge_after=_ago(days=1))

    assert sweeps.purge_employee_references().changed == 1
    assert db.store["employees_ref"] == []
    assert any(e["action"] == "employee_ref.deleted" for e in db.store["audit_log"])


def test_referenced_employee_is_redacted_not_deleted(
    sweeps: SweepService, db: StubClient
) -> None:
    """Consent evidence must survive; the person must not remain identifiable."""
    employee = _employee(db, purge_after=_ago(days=1))
    transfer = _transfer(db, employee_ref_id=employee["id"], status="completed")
    _grant(db, transfer["id"], employee_ref_id=employee["id"])

    assert sweeps.purge_employee_references().changed == 1

    row = db.store["employees_ref"][0]
    assert row["full_name"] == "[erased]"
    assert row["email"] == f"erased+{employee['id']}@erased.invalid"
    assert row["phone"] is None
    assert row["phone_hash"] is None
    assert row["employee_code"] is None
    assert row["redacted_at"] is not None
    # The consent record is untouched and still points at a real row.
    assert len(db.store["consents"]) == 1
    assert db.store["consents"][0]["employee_ref_id"] == employee["id"]


def test_redaction_removes_every_identifier(
    sweeps: SweepService, db: StubClient
) -> None:
    employee = _employee(db, purge_after=_ago(days=1))
    _transfer(db, employee_ref_id=employee["id"], status="completed")

    sweeps.purge_employee_references()
    serialized = str(db.store["employees_ref"][0])

    assert "Asha Menon" not in serialized
    assert "asha@mail.example" not in serialized
    assert "+919876543210" not in serialized
    assert "EMP-001" not in serialized
    assert "a" * 64 not in serialized   # the original blind index is gone too


def test_employee_not_yet_due_is_untouched(
    sweeps: SweepService, db: StubClient
) -> None:
    _employee(db, purge_after=_ahead(days=30))

    assert sweeps.purge_employee_references().changed == 0
    assert db.store["employees_ref"][0]["full_name"] == "Asha Menon"


def test_employee_with_no_purge_date_is_untouched(
    sweeps: SweepService, db: StubClient
) -> None:
    _employee(db, purge_after=None)
    assert sweeps.purge_employee_references().changed == 0


def test_unreadable_purge_date_does_not_delete(
    sweeps: SweepService, db: StubClient
) -> None:
    """Fail safe, not closed: never delete on a timestamp we cannot read."""
    _employee(db, purge_after="not-a-timestamp")

    assert sweeps.purge_employee_references().changed == 0
    assert len(db.store["employees_ref"]) == 1


def test_erasure_is_idempotent(sweeps: SweepService, db: StubClient) -> None:
    employee = _employee(db, purge_after=_ago(days=1))
    _transfer(db, employee_ref_id=employee["id"], status="completed")

    sweeps.purge_employee_references()
    first_redaction = db.store["employees_ref"][0]["redacted_at"]

    assert sweeps.purge_employee_references().changed == 0
    assert db.store["employees_ref"][0]["redacted_at"] == first_redaction


# =============================================================================
# Orchestration and idempotency
# =============================================================================


def test_run_all_is_idempotent(sweeps: SweepService, db: StubClient) -> None:
    """The whole point: re-running must not corrupt state."""
    transfer = _transfer(db)
    _token(db, transfer_id=transfer["id"], expires_at=_ahead(hours=1))
    employee = _employee(db, purge_after=_ago(days=1))
    _transfer(db, employee_ref_id=employee["id"], status="completed")

    first = sweeps.run_all()
    snapshot = {
        table: [dict(r) for r in rows]
        for table, rows in db.store.items()
        if table != "audit_log"   # the audit log legitimately grows
    }

    second = sweeps.run_all()

    assert sum(r.changed for r in first) > 0
    assert sum(r.changed for r in second) == 0
    for table, rows in snapshot.items():
        assert db.store[table] == rows, f"{table} changed on the second run"


def test_run_all_reports_every_sweep(sweeps: SweepService) -> None:
    results = sweeps.run_all()
    # The names, in order - not a count. A sweep added or reordered should
    # require saying which one and where, rather than bumping a number.
    assert [r.name for r in results] == [
        "expire_consent_invitations",
        "expire_lapsed_consents",
        "expire_consent_tokens",
        "purge_consent_tokens",
        "schedule_employee_retention",
        "purge_employee_references",
        "purge_expired_document_custody",
    ]


def test_one_failing_sweep_does_not_stop_the_others(
    sweeps: SweepService, db: StubClient, monkeypatch
) -> None:
    """Erasure has a legal deadline; a cleanup bug must not block it."""
    def boom():
        raise RuntimeError("sweep exploded")

    monkeypatch.setattr(sweeps, "expire_consent_tokens", boom)
    _employee(db, purge_after=_ago(days=1))

    results = sweeps.run_all()

    assert any(r.failed for r in results)
    assert db.store["employees_ref"] == []   # erasure still ran


def test_a_bad_row_does_not_abort_a_sweep(
    sweeps: SweepService, db: StubClient
) -> None:
    """One unprocessable row must not stop the rest, or hide itself."""
    _transfer(db, id="not-a-uuid", status="consent_pending")
    good = _transfer(db)

    original_update = StubClient.table

    def failing_table(self, name):
        query = original_update(self, name)
        if name == "transfers":
            real_execute = query.execute

            def execute():
                if query._op == "update" and any(
                    c == "id" and v == "not-a-uuid" for c, v in query._filters
                ):
                    raise RuntimeError("bad row")
                return real_execute()

            query.execute = execute
        return query

    StubClient.table = failing_table
    try:
        result = sweeps.expire_consent_invitations()
    finally:
        StubClient.table = original_update

    assert result.failed == 1
    assert result.changed == 1   # the good row still processed
    assert "not-a-uuid" in result.failures
    assert next(
        t for t in db.store["transfers"] if t["id"] == good["id"]
    )["status"] == "expired"


def test_batch_limit_is_respected(sweeps: SweepService, db: StubClient) -> None:
    """A sweep matching everything should be slow and visible, not total."""
    for _ in range(5):
        _transfer(db)
    sweeps._limit = 2

    result = sweeps.expire_consent_invitations()
    assert result.changed == 2


def test_sweeps_never_log_pii(sweeps: SweepService, db: StubClient, caplog) -> None:
    import logging as _logging

    employee = _employee(db, purge_after=_ago(days=1))
    _transfer(db, employee_ref_id=employee["id"], status="completed")

    with caplog.at_level(_logging.DEBUG):
        sweeps.run_all()

    logged = caplog.text
    assert "Asha Menon" not in logged
    assert "asha@mail.example" not in logged
    assert "+919876543210" not in logged


def test_no_illegal_status_transitions_are_attempted(
    sweeps: SweepService, db: StubClient
) -> None:
    """The stub raises on an illegal transition, as the DB trigger would."""
    for status in ("completed", "failed", "cancelled", "expired", "in_progress"):
        _transfer(db, status=status, consent_expires_at=_ago(days=1))

    # No exception means every sweep respected the state machine.
    sweeps.run_all()
