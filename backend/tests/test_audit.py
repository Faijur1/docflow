"""Audit query and chain verification tests.

The stub raises on ANY write to audit_log or consents, so a query path that
mutates evidence fails a test rather than passing silently. It also honours
.eq(), .or_(), .lt(), .gte(), .lte(), and .limit(), so scoping, filtering, and
pagination are genuinely exercised rather than assumed.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.schema_rules import enforce as enforce_checks

from app.core.exceptions import NotFoundError
from app.schemas.audit import AuditQueryParams
from app.services.audit_query import AuditQueryService, AuditScope


class WriteToEvidence(Exception):
    """Mirrors the append-only triggers and the missing DELETE privilege."""


class _Query:
    def __init__(self, store: dict, table: str, rpc_results: dict) -> None:
        self._store = store
        self._table = table
        self._rpc = rpc_results
        self._filters: list[tuple[str, object]] = []
        self._or: list[tuple[str, str]] = []
        self._range: list[tuple[str, str, object]] = []
        self._op = "select"
        self._limit: int | None = None
        self._desc = False
        self._order_by: str | None = None

    def select(self, *_a, **_k):
        self._op = "select"
        return self

    def insert(self, data):
        if self._table in ("audit_log", "consents"):
            raise WriteToEvidence(f"{self._table} must not be written on a read path")
        self._op = "insert"
        return self

    def update(self, data):
        if self._table in ("audit_log", "consents"):
            raise WriteToEvidence(f"{self._table} is append-only")
        self._op = "update"
        return self

    def delete(self):
        if self._table in ("audit_log", "consents"):
            raise WriteToEvidence(f"{self._table} is append-only")
        self._op = "delete"
        return self

    def eq(self, column, value):
        self._filters.append((column, value))
        return self

    def or_(self, expression: str):
        for clause in expression.split(","):
            column, op, value = clause.split(".", 2)
            assert op == "eq"
            self._or.append((column, value))
        return self

    def lt(self, column, value):
        self._range.append((column, "lt", value))
        return self

    def gte(self, column, value):
        self._range.append((column, "gte", value))
        return self

    def lte(self, column, value):
        self._range.append((column, "lte", value))
        return self

    def order(self, column=None, desc=False, **_k):
        self._order_by, self._desc = column, desc
        return self

    def limit(self, count=None, *_a, **_k):
        self._limit = count
        return self

    def _matches(self, row: dict) -> bool:
        if not all(row.get(c) == v for c, v in self._filters):
            return False
        if self._or and not any(row.get(c) == v for c, v in self._or):
            return False
        for column, op, value in self._range:
            actual = row.get(column)
            if actual is None:
                return False
            if op == "lt" and not actual < value:
                return False
            if op == "gte" and not str(actual) >= str(value):
                return False
            if op == "lte" and not str(actual) <= str(value):
                return False
        return True

    def execute(self):
        rows = [r for r in self._store.get(self._table, []) if self._matches(r)]
        if self._order_by:
            rows = sorted(
                rows, key=lambda r: r.get(self._order_by) or 0, reverse=self._desc
            )
        if self._limit is not None:
            rows = rows[: self._limit]
        return _Result([dict(r) for r in rows])


class _Result:
    def __init__(self, data) -> None:
        self.data = data


class _RpcBuilder:
    def __init__(self, data) -> None:
        self._data = data

    def execute(self):
        return _Result(self._data)


class StubClient:
    def __init__(self) -> None:
        self.store: dict[str, list[dict]] = {
            "audit_log": [], "transfers": [], "consents": [],
        }
        self.rpc_results: dict[str, list] = {
            "chain_summary": [
                {"chain_name": "consents", "row_count": 0, "first_seq": None,
                 "last_seq": None},
                {"chain_name": "audit_log", "row_count": 0, "first_seq": None,
                 "last_seq": None},
            ],
            "verify_consent_chain": [],
            "verify_audit_chain": [],
            "verify_consent_record": [],
        }

    def table(self, name: str) -> _Query:
        return _Query(self.store, name, self.rpc_results)

    def rpc(self, name: str, params: dict | None = None):
        # The real client returns a builder that must be .execute()d; matching
        # that shape here keeps the stub honest about the call pattern.
        return _RpcBuilder(self.rpc_results.get(name, []))


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------

CO_A = "11111111-1111-1111-1111-111111111111"
CO_B = "22222222-2222-2222-2222-222222222222"
CO_C = "99999999-9999-9999-9999-999999999999"

_seq = iter(range(1, 10_000))


def _audit(db: StubClient, **overrides) -> dict:
    row = {
        "seq": next(_seq),
        "id": str(uuid.uuid4()),
        "actor_type": "api_client",
        "actor_id": str(uuid.uuid4()),
        "company_id": CO_A,
        "action": "transfer.created",
        "entity_type": "transfer",
        "entity_id": str(uuid.uuid4()),
        "transfer_id": None,
        "outcome": "success",
        "ip_address": "203.0.113.9",
        "user_agent": "Mozilla/5.0",
        "request_id": str(uuid.uuid4()),
        "metadata": {},
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "prev_hash": "0" * 64,
        "record_hash": uuid.uuid4().hex * 2,
    }
    row.update(overrides)
    db.store["audit_log"].append(row)
    return row


def _transfer(db: StubClient, **overrides) -> dict:
    row = {
        "id": str(uuid.uuid4()),
        "from_company_id": CO_A,
        "to_company_id": CO_B,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    row.update(overrides)
    db.store["transfers"].append(row)
    return row


@pytest.fixture
def db() -> StubClient:
    return StubClient()


@pytest.fixture
def service(db: StubClient) -> AuditQueryService:
    return AuditQueryService(db)


def _company(company_id: str) -> AuditScope:
    return AuditScope(company_id=uuid.UUID(company_id))


OVERSIGHT = AuditScope(oversight=True)


# =============================================================================
# Scope construction
# =============================================================================


def test_scope_cannot_be_both_oversight_and_company() -> None:
    with pytest.raises(ValueError):
        AuditScope(company_id=uuid.UUID(CO_A), oversight=True)


def test_scope_cannot_be_unrestricted_by_accident() -> None:
    """An unscoped query must require an explicit oversight flag."""
    with pytest.raises(ValueError):
        AuditScope()


# =============================================================================
# Read-only guarantee
# =============================================================================


def test_query_paths_never_write_to_evidence(
    service: AuditQueryService, db: StubClient
) -> None:
    """The stub raises on any write to audit_log or consents."""
    transfer = _transfer(db)
    _audit(db, transfer_id=transfer["id"])

    service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )
    service.get_transfer_trail(
        transfer_id=uuid.UUID(transfer["id"]), scope=_company(CO_A), limit=50
    )
    service.verify_chains()
    # No WriteToEvidence raised.


def test_verification_does_not_alter_the_records(
    service: AuditQueryService, db: StubClient
) -> None:
    entry = _audit(db)
    snapshot = dict(entry)

    service.verify_chains()

    assert db.store["audit_log"][0] == snapshot


# =============================================================================
# Tenant scoping
# =============================================================================


def test_company_sees_only_its_own_entries(
    service: AuditQueryService, db: StubClient
) -> None:
    _audit(db, company_id=CO_A)
    _audit(db, company_id=CO_C)

    entries, _cursor, _more, _complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )

    assert len(entries) == 1
    assert entries[0]["company_id"] == CO_A


def test_releasing_company_sees_entries_on_its_own_transfers(
    service: AuditQueryService, db: StubClient
) -> None:
    """A transfer event is stamped with the RECEIVING company.

    Without the transfer clause in the scope, the releasing company would be
    unable to see the audit trail of its own transfers.
    """
    transfer = _transfer(db, from_company_id=CO_A, to_company_id=CO_B)
    _audit(db, company_id=CO_B, transfer_id=transfer["id"])

    entries, _c, _m, _complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )

    assert len(entries) == 1
    assert entries[0]["transfer_id"] == transfer["id"]


def test_unrelated_company_sees_nothing(
    service: AuditQueryService, db: StubClient
) -> None:
    transfer = _transfer(db, from_company_id=CO_A, to_company_id=CO_B)
    _audit(db, company_id=CO_B, transfer_id=transfer["id"])

    entries, _c, _m, _complete = service.query_trail(
        scope=_company(CO_C), params=AuditQueryParams(), limit=50
    )
    assert entries == []


def test_transfer_trail_requires_party_membership(
    service: AuditQueryService, db: StubClient
) -> None:
    transfer = _transfer(db, from_company_id=CO_A, to_company_id=CO_B)
    _audit(db, transfer_id=transfer["id"])

    for company in (CO_A, CO_B):
        assert service.get_transfer_trail(
            transfer_id=uuid.UUID(transfer["id"]),
            scope=_company(company), limit=50,
        )

    # A non-party gets 404, not 403 - existence is not confirmed.
    with pytest.raises(NotFoundError):
        service.get_transfer_trail(
            transfer_id=uuid.UUID(transfer["id"]),
            scope=_company(CO_C), limit=50,
        )


def test_unknown_transfer_and_forbidden_transfer_behave_identically(
    service: AuditQueryService, db: StubClient
) -> None:
    transfer = _transfer(db, from_company_id=CO_A, to_company_id=CO_B)

    with pytest.raises(NotFoundError) as forbidden:
        service.get_transfer_trail(
            transfer_id=uuid.UUID(transfer["id"]), scope=_company(CO_C), limit=50
        )
    with pytest.raises(NotFoundError) as missing:
        service.get_transfer_trail(
            transfer_id=uuid.uuid4(), scope=_company(CO_C), limit=50
        )

    assert str(forbidden.value) == str(missing.value)


def test_oversight_sees_every_tenant(
    service: AuditQueryService, db: StubClient
) -> None:
    _audit(db, company_id=CO_A)
    _audit(db, company_id=CO_B)
    _audit(db, company_id=CO_C)

    entries, _c, _m, _complete = service.query_trail(
        scope=OVERSIGHT, params=AuditQueryParams(), limit=50
    )
    assert len(entries) == 3


# =============================================================================
# PII omission
# =============================================================================


def test_company_responses_omit_ip_and_user_agent(
    service: AuditQueryService, db: StubClient
) -> None:
    """These are personal data - often the employee's own IP at consent time."""
    _audit(db, company_id=CO_A, ip_address="203.0.113.9", user_agent="Mozilla/5.0")

    entries, _c, _m, _complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )

    assert "ip_address" not in entries[0]
    assert "user_agent" not in entries[0]
    assert "request_id" not in entries[0]
    assert "203.0.113.9" not in str(entries[0])


def test_oversight_responses_include_ip_for_incident_response(
    service: AuditQueryService, db: StubClient
) -> None:
    _audit(db, company_id=CO_A, ip_address="203.0.113.9")

    entries, _c, _m, _complete = service.query_trail(
        scope=OVERSIGHT, params=AuditQueryParams(), limit=50
    )
    assert entries[0]["ip_address"] == "203.0.113.9"


def test_transfer_trail_also_omits_pii_for_companies(
    service: AuditQueryService, db: StubClient
) -> None:
    transfer = _transfer(db)
    _audit(db, transfer_id=transfer["id"], ip_address="203.0.113.9")

    entries = service.get_transfer_trail(
        transfer_id=uuid.UUID(transfer["id"]), scope=_company(CO_A), limit=50
    )
    assert "ip_address" not in entries[0]


def test_prev_hash_is_never_exposed(
    service: AuditQueryService, db: StubClient
) -> None:
    """It is meaningful only inside a full-chain walk and invites confusion."""
    _audit(db, company_id=CO_A)

    for scope in (_company(CO_A), OVERSIGHT):
        entries, _c, _m, _complete = service.query_trail(
            scope=scope, params=AuditQueryParams(), limit=50
        )
        assert "prev_hash" not in entries[0]
        assert "record_hash" in entries[0]   # this one is deliberately kept


# =============================================================================
# Filtering and pagination
# =============================================================================


def test_filter_by_action(service: AuditQueryService, db: StubClient) -> None:
    _audit(db, company_id=CO_A, action="consent.granted")
    _audit(db, company_id=CO_A, action="transfer.created")

    entries, _c, _m, _complete = service.query_trail(
        scope=_company(CO_A),
        params=AuditQueryParams(action="consent.granted"),
        limit=50,
    )
    assert len(entries) == 1
    assert entries[0]["action"] == "consent.granted"


def test_filter_by_outcome(service: AuditQueryService, db: StubClient) -> None:
    _audit(db, company_id=CO_A, outcome="success")
    _audit(db, company_id=CO_A, outcome="denied")

    entries, _c, _m, _complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(outcome="denied"), limit=50
    )
    assert len(entries) == 1
    assert entries[0]["outcome"] == "denied"


def test_filter_by_date_range(service: AuditQueryService, db: StubClient) -> None:
    old = datetime.now(timezone.utc) - timedelta(days=30)
    recent = datetime.now(timezone.utc) - timedelta(hours=1)
    _audit(db, company_id=CO_A, occurred_at=old.isoformat())
    _audit(db, company_id=CO_A, occurred_at=recent.isoformat())

    entries, _c, _m, _complete = service.query_trail(
        scope=_company(CO_A),
        params=AuditQueryParams(
            occurred_from=datetime.now(timezone.utc) - timedelta(days=1)
        ),
        limit=50,
    )
    assert len(entries) == 1


def test_action_filter_rejects_a_like_pattern() -> None:
    """A caller-supplied pattern is a cheap way to force a table scan."""
    for bad in ["%", "consent.%", "'; DROP TABLE", "Consent.Granted"]:
        with pytest.raises(Exception):
            AuditQueryParams(action=bad)


def test_pagination_walks_the_whole_trail_without_repeats(
    service: AuditQueryService, db: StubClient
) -> None:
    for _ in range(25):
        _audit(db, company_id=CO_A)

    seen: list[int] = []
    cursor = None
    for _ in range(10):   # bounded, so a broken cursor cannot loop forever
        entries, cursor, has_more, _complete = service.query_trail(
            scope=_company(CO_A),
            params=AuditQueryParams(before_seq=cursor),
            limit=10,
        )
        seen.extend(e["seq"] for e in entries)
        if not has_more:
            break

    assert len(seen) == 25
    assert len(set(seen)) == 25          # no row returned twice
    assert seen == sorted(seen, reverse=True)   # newest first, monotonic


def test_page_size_is_capped_regardless_of_request(
    service: AuditQueryService, db: StubClient
) -> None:
    from app.core.config import settings

    for _ in range(settings.AUDIT_MAX_PAGE_SIZE + 50):
        _audit(db, company_id=CO_A)

    entries, _c, _m, _complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=10_000
    )
    assert len(entries) <= settings.AUDIT_MAX_PAGE_SIZE


def test_cursor_is_null_on_the_final_page(
    service: AuditQueryService, db: StubClient
) -> None:
    _audit(db, company_id=CO_A)

    entries, cursor, has_more, _complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )
    assert len(entries) == 1
    assert has_more is False
    assert cursor is None


# =============================================================================
# Chain verification
# =============================================================================


def test_intact_chains_are_reported_intact(
    service: AuditQueryService, db: StubClient
) -> None:
    db.rpc_results["chain_summary"] = [
        {"chain_name": "consents", "row_count": 120, "first_seq": 1, "last_seq": 120},
        {"chain_name": "audit_log", "row_count": 900, "first_seq": 1, "last_seq": 900},
    ]

    report = service.verify_chains()

    assert report["all_chains_intact"] is True
    assert all(c["intact"] for c in report["chains"])
    # The count is always reported: "no breaks" over 3 rows means far less than
    # over 3 million, and omitting it invites that ambiguity.
    consents = next(c for c in report["chains"] if c["chain"] == "consents")
    assert consents["rows_checked"] == 120


def test_a_break_names_the_exact_sequence(
    service: AuditQueryService, db: StubClient
) -> None:
    """The whole point of the chain: say precisely where tampering occurred."""
    broken_id = str(uuid.uuid4())
    db.rpc_results["verify_consent_chain"] = [
        {"seq": 42, "consent_id": broken_id,
         "problem": "record_hash mismatch: row content was altered"}
    ]
    db.rpc_results["chain_summary"] = [
        {"chain_name": "consents", "row_count": 120, "first_seq": 1, "last_seq": 120},
        {"chain_name": "audit_log", "row_count": 900, "first_seq": 1, "last_seq": 900},
    ]

    report = service.verify_chains()

    assert report["all_chains_intact"] is False
    consents = next(c for c in report["chains"] if c["chain"] == "consents")
    assert consents["intact"] is False
    assert consents["breaks"][0]["seq"] == 42
    assert consents["breaks"][0]["record_id"] == broken_id
    assert "altered" in consents["breaks"][0]["problem"]


def test_audit_chain_break_uses_the_right_id_field(
    service: AuditQueryService, db: StubClient
) -> None:
    """verify_audit_chain returns audit_id, not consent_id."""
    broken_id = str(uuid.uuid4())
    db.rpc_results["verify_audit_chain"] = [
        {"seq": 7, "audit_id": broken_id, "problem": "prev_hash mismatch"}
    ]

    report = service.verify_chains()
    audit_chain = next(c for c in report["chains"] if c["chain"] == "audit_log")

    assert audit_chain["breaks"][0]["record_id"] == broken_id


def test_both_chains_are_always_reported(service: AuditQueryService) -> None:
    report = service.verify_chains()
    assert {c["chain"] for c in report["chains"]} == {"consents", "audit_log"}


# =============================================================================
# Single-record verification
# =============================================================================


def _seed_consent(db: StubClient, transfer_id: str) -> str:
    consent_id = str(uuid.uuid4())
    db.store["consents"].append({"id": consent_id, "transfer_id": transfer_id})
    db.rpc_results["verify_consent_record"] = [
        {"consent_id": consent_id, "seq": 5, "content_intact": True,
         "links_to_prev": True, "stored_hash": "a" * 64, "computed_hash": "a" * 64}
    ]
    return consent_id


def test_company_can_verify_its_own_consent_record(
    service: AuditQueryService, db: StubClient
) -> None:
    transfer = _transfer(db, from_company_id=CO_A, to_company_id=CO_B)
    consent_id = _seed_consent(db, transfer["id"])

    result = service.verify_consent_record(
        consent_id=uuid.UUID(consent_id), scope=_company(CO_A)
    )

    assert result["content_intact"] is True
    assert result["links_to_previous"] is True


def test_company_cannot_verify_another_companys_consent(
    service: AuditQueryService, db: StubClient
) -> None:
    transfer = _transfer(db, from_company_id=CO_A, to_company_id=CO_B)
    consent_id = _seed_consent(db, transfer["id"])

    with pytest.raises(NotFoundError):
        service.verify_consent_record(
            consent_id=uuid.UUID(consent_id), scope=_company(CO_C)
        )


def test_tampered_record_is_reported_as_such(
    service: AuditQueryService, db: StubClient
) -> None:
    transfer = _transfer(db, from_company_id=CO_A, to_company_id=CO_B)
    consent_id = _seed_consent(db, transfer["id"])
    db.rpc_results["verify_consent_record"] = [
        {"consent_id": consent_id, "seq": 5, "content_intact": False,
         "links_to_prev": True, "stored_hash": "a" * 64, "computed_hash": "b" * 64}
    ]

    result = service.verify_consent_record(
        consent_id=uuid.UUID(consent_id), scope=_company(CO_A)
    )

    assert result["content_intact"] is False
    assert result["stored_hash"] != result["computed_hash"]


def test_unknown_consent_record_is_not_found(
    service: AuditQueryService, db: StubClient
) -> None:
    with pytest.raises(NotFoundError):
        service.verify_consent_record(
            consent_id=uuid.uuid4(), scope=_company(CO_A)
        )


# -----------------------------------------------------------------------------
# An incomplete scope says so
# -----------------------------------------------------------------------------


def test_scope_is_complete_for_an_ordinary_company(
    service: AuditQueryService, db: StubClient
) -> None:
    _transfer(db)
    _audit(db, company_id=CO_A)

    _entries, _cursor, _more, complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )

    assert complete is True


def test_hitting_the_transfer_cap_is_reported(
    service: AuditQueryService, db: StubClient, monkeypatch
) -> None:
    """The aggregate trail stops covering the oldest transfers, silently.

    Nothing about the response looks different: the page is simply shorter,
    and a reader cannot tell a transfer with no history from one that fell
    outside the scope. For an audit trail that is the worst property to have,
    so the incompleteness is stated rather than left to be inferred.
    """
    from app.services import audit_query

    monkeypatch.setattr(
        audit_query.settings, "AUDIT_TRANSFER_SCOPE_LIMIT", 3, raising=False
    )
    for _ in range(3):
        _transfer(db)
    _audit(db, company_id=CO_A)

    _entries, _cursor, _more, complete = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )

    assert complete is False


def test_the_cap_is_also_logged(
    service: AuditQueryService, db: StubClient, monkeypatch, caplog
) -> None:
    """An operator should not have to read a JSON field to find out.

    The response tells the reader; the log tells whoever can raise the limit.
    """
    import logging

    from app.services import audit_query

    monkeypatch.setattr(
        audit_query.settings, "AUDIT_TRANSFER_SCOPE_LIMIT", 2, raising=False
    )
    for _ in range(2):
        _transfer(db)

    with caplog.at_level(logging.WARNING):
        service.query_trail(
            scope=_company(CO_A), params=AuditQueryParams(), limit=50
        )

    logged = chr(10).join(r.getMessage() for r in caplog.records)
    assert "cap" in logged
    assert "AUDIT_TRANSFER_SCOPE_LIMIT" in logged


def test_completeness_does_not_leak_between_queries(
    service: AuditQueryService, db: StubClient, monkeypatch
) -> None:
    """Reset per call, not per instance.

    A truthy value carried over from an earlier query would report a complete
    scope for an incomplete one - and the direction of that mistake is the
    dangerous one.
    """
    from app.services import audit_query

    monkeypatch.setattr(
        audit_query.settings, "AUDIT_TRANSFER_SCOPE_LIMIT", 2, raising=False
    )
    for _ in range(2):
        _transfer(db)

    _e, _c, _m, first = service.query_trail(
        scope=_company(CO_A), params=AuditQueryParams(), limit=50
    )
    assert first is False

    # A single-transfer query does not consult the capped list at all.
    one = _transfer(db, from_company_id=CO_A)
    _e2, _c2, _m2, second = service.query_trail(
        scope=_company(CO_A),
        params=AuditQueryParams(transfer_id=uuid.UUID(one["id"])),
        limit=50,
    )
    assert second is True, "completeness leaked from the previous query"
