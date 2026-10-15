"""Transfer service tests.

Runs in-process against a stub Supabase client. The stub enforces .eq() and
.or_() filters, so a missing tenant filter fails a test rather than passing
silently, and it reproduces the 0009 reconcile trigger so checksum agreement is
decided the same way the database decides it.
"""

from __future__ import annotations

import uuid

from postgrest.exceptions import APIError
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from tests.schema_rules import enforce as enforce_checks

from app.core.delivery_grant import InvalidGrantError, issue_grant, verify_grant
from app.core.exceptions import ConsentRequiredError, NotFoundError
from app.core.url_safety import UnsafeUrlError, resolve_safe_url
from app.schemas.transfer import (
    DocumentReceiptInput,
    EmployeeReferenceInput,
    TransferCreateRequest,
)
from app.services.audit_service import AuditService
from app.services.connectors import NullConnector
from app.services.transfer_service import (
    CompanyNotEligibleError,
    DocumentScopeError,
    InvalidDeliveryEndpointError,
    NotATransferPartyError,
    TransferService,
    TransferStateError,
)


# -----------------------------------------------------------------------------
# Stub database
# -----------------------------------------------------------------------------



# Unique indexes the database actually has, as key functions over a row.
#
# Modelled here for the same reason schema_rules models CHECK constraints: a
# service that relies on the database to refuse a duplicate has no coverage at
# all if the stub accepts one, and the test passes against code that would fail
# in production.
#
# A key function returning None means the index does not apply to that row -
# a partial index, in other words.
_UNIQUE_INDEXES: dict[str, list] = {
    # Primary keys. Obvious, and absent until a test appended a second row with
    # an id the fixture had already used: the duplicate was accepted, limit(1)
    # returned the first, and the failure looked like a service bug.
    "companies": [lambda r: ("pk", r.get("id"))],
    "company_users": [lambda r: ("pk", r.get("id")),
                      lambda r: ("email", (r.get("email") or "").lower())],
    "transfer_assignments": [
        # transfer_assignments_one_live_claim: at most one live claim per
        # (transfer, company). This index IS the concurrency control for two
        # people claiming at once, so a stub that accepted duplicates would let
        # the double-claim test pass against a service that never checked.
        lambda r: (
            ("one_live", r.get("transfer_id"), r.get("company_id"))
            if not r.get("released_at")
            else None
        ),
    ],
    "company_domain_verifications": [
        # company_domain_verifications_one_live: at most one outstanding code
        # per company, so a second request has to supersede the first rather
        # than leaving two codes that both work.
        lambda r: (
            ("one_live", r.get("company_id"))
            if not r.get("verified_at") and not r.get("invalidated_at")
            else None
        ),
    ],
    "company_locations": [
        # (company_id, lower(name)) - the constraint routing depends on.
        lambda r: ("name", r.get("company_id"), (r.get("name") or "").strip().lower()),
        # (company_id, lower(code)) WHERE code IS NOT NULL
        lambda r: (
            ("code", r.get("company_id"), r["code"].strip().lower())
            if r.get("code")
            else None
        ),
    ],
}


def _assert_unique(table: str, row: dict, rows: list, *, replacing: dict | None = None) -> None:
    """Raise the same error PostgREST returns, so callers can catch it."""
    for key_of in _UNIQUE_INDEXES.get(table, []):
        key = key_of(row)
        if key is None:
            continue
        for other in rows:
            if other is replacing:
                continue
            if key_of(other) == key:
                raise APIError(
                    {
                        "message": f"duplicate key value violates unique constraint on {table}",
                        "code": "23505",
                        "hint": None,
                        "details": None,
                    }
                )


def _split_top_level(expression: str) -> list[str]:
    """Split on commas that are not inside parentheses.

    A plain split(",") would tear "and(a.eq.1,b.in.(x,y))" into fragments.
    """
    parts, depth, current = [], 0, []
    for char in expression:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    if current:
        parts.append("".join(current))
    return [p for p in parts if p]


class _Query:
    def __init__(self, store: dict, table: str) -> None:
        self._store = store
        self._table = table
        self._filters: list[tuple[str, object]] = []
        self._in: list[tuple[str, set]] = []
        self._not_in: list[tuple[str, set]] = []
        self._ranges: list[tuple[str, str, str]] = []
        self._order: tuple[str, bool] | None = None
        self._or: list[tuple[str, str]] = []
        # Each entry is one and(...) group inside the OR.
        self._or_groups: list[list[tuple]] = []
        self._ilike: tuple[str, str] | None = None
        self._op = "select"
        self._payload: dict = {}
        self._columns: list[str] | None = None
        self._want_count = False
        self._range: tuple[int, int] | None = None

    def range(self, start: int, end: int):
        """Inclusive row range, as PostgREST implements it."""
        self._range = (start, end)
        return self

    def select(self, columns: str = "*", *_a, count: str | None = None, **_k):
        self._op = "select"
        # PostgREST returns the total matching-row count alongside the page.
        self._want_count = count == "exact"
        # Honour the projection like PostgREST does, so a query that selects
        # too many columns fails a test instead of silently over-returning.
        if columns and columns != "*":
            self._columns = [c.strip() for c in columns.split(",") if "(" not in c]
        return self

    def insert(self, data: dict):
        self._op, self._payload = "insert", data
        return self

    def update(self, data: dict):
        self._op, self._payload = "update", data
        return self

    def eq(self, column: str, value):
        self._filters.append((column, value))
        return self

    def is_(self, column: str, value):
        self._filters.append((column, None if value == "null" else value))
        return self

    def filter(self, column: str, operator: str, criteria: str):
        """PostgREST's generic filter, for the operators with no method.

        Only "in" and "not.in" are understood, which is what the claim queue
        uses: PostgREST cannot express NOT EXISTS, so "unclaimed" is written
        as a NOT IN over the ids this company holds claims on.
        """
        members = {v for v in criteria.strip("()").split(",") if v}
        if operator == "not.in":
            self._not_in.append((column, members))
        elif operator == "in":
            self._in.append((column, members))
        else:
            raise AssertionError(f"stub cannot parse filter operator {operator!r}")
        return self

    def in_(self, column: str, values):
        """Set membership, as PostgREST's in. An empty set matches nothing."""
        self._in.append((column, {str(v) for v in values}))
        return self

    def or_(self, expression: str):
        """Parses the PostgREST form, including one nested and(...).

        Two shapes are used by this codebase:

            col.eq.v,col2.eq.v2
            col.eq.v,and(col2.eq.v2,col3.in.(a,b,c))

        The nested form is how the location filter says "everything received,
        plus only the releases for this branch" in ONE query. A stub that
        ignored the and() would widen the OR to "everything received or
        anything released", which is precisely the leak the filter exists to
        prevent - and every test would still pass.
        """
        for clause in _split_top_level(expression):
            if clause.startswith("and(") and clause.endswith(")"):
                conjunction = []
                for inner in _split_top_level(clause[4:-1]):
                    column, op, value = inner.split(".", 2)
                    if op == "in":
                        members = {
                            v for v in value.strip("()").split(",") if v
                        }
                        conjunction.append(("in", column, members))
                    elif op == "eq":
                        conjunction.append(("eq", column, value))
                    else:
                        raise AssertionError(f"stub cannot parse op {op!r}")
                self._or_groups.append(conjunction)
                continue
            column, op, value = clause.split(".", 2)
            assert op == "eq", "stub supports only eq or a nested and() in or_"
            self._or.append((column, value))
        return self

    def gte(self, column: str, value):
        """Lower bound, as PostgREST's gte.

        Used by the durable per-transfer consent budget, which counts tokens
        issued inside a window. Comparing as strings is correct for the ISO
        timestamps this codebase stores, which sort lexically.
        """
        self._ranges.append((column, value, "gte"))
        return self

    def lte(self, column: str, value):
        self._ranges.append((column, value, "lte"))
        return self

    def lt(self, column: str, value):
        self._ranges.append((column, value, "lt"))
        return self

    def ilike(self, column: str, pattern: str):
        self._ilike = (column, pattern)
        return self

    def order(self, column: str = None, *, desc: bool = False, **_k):
        """Sort, as PostgREST does.

        Previously a no-op, which meant a test asserting on order was really
        asserting on insertion sequence - and passed against a service that
        never sorted at all.
        """
        if column:
            self._order = (column, desc)
        return self

    def limit(self, *_a, **_k):
        return self

    def _matches(self, row: dict) -> bool:
        for column, bound, op in self._ranges:
            actual = row.get(column)
            if actual is None:
                return False
            if op == "gte" and not str(actual) >= str(bound):
                return False
            if op == "lte" and not str(actual) <= str(bound):
                return False
            if op == "lt" and not str(actual) < str(bound):
                return False
        if not all(row.get(c) == v for c, v in self._filters):
            return False
        if not all(str(row.get(c)) in v for c, v in self._in):
            return False
        if any(str(row.get(c)) in v for c, v in self._not_in):
            return False
        if self._or or self._or_groups:
            if not (
                any(row.get(c) == v for c, v in self._or)
                or any(
                    all(
                        str(row.get(col)) in members
                        if op == "in"
                        else row.get(col) == members
                        for op, col, members in group
                    )
                    for group in self._or_groups
                )
            ):
                return False
        if self._ilike:
            column, pattern = self._ilike
            value = str(row.get(column) or "").lower()
            if not value.startswith(pattern.rstrip("%").lower()):
                return False
        return True

    @staticmethod
    def _reconcile(row: dict) -> dict:
        """Mirrors the 0009 trigger: the database decides checksum agreement."""
        if row.get("sender_checksum") and row.get("receiver_checksum"):
            same = (
                row["sender_checksum"] == row["receiver_checksum"]
                and row.get("sender_size_bytes") == row.get("receiver_size_bytes")
            )
            row["status"] = "confirmed" if same else "mismatched"
        elif row.get("sender_checksum") and row.get("status") == "pending":
            row["status"] = "delivered"
        return row

    def execute(self):
        rows = self._store.setdefault(self._table, [])

        if self._op == "insert":
            # PostgREST accepts a list and inserts every element in one round
            # trip, which is how a batch persists all its rows at once. Each
            # one still goes through the same defaults and CHECK rules.
            if isinstance(self._payload, list):
                inserted = []
                for item in self._payload:
                    inserted.extend(self._insert_one(item, rows))
                return _Result(inserted)
            return _Result(self._insert_one(self._payload, rows))

        matched = [r for r in rows if self._matches(r)]

        if self._op == "update":
            for row in matched:
                merged = {**row, **self._payload}
                _assert_unique(self._table, merged, rows, replacing=row)
                row.update(self._payload)
                if self._table == "transfer_documents":
                    self._reconcile(row)
            return _Result(matched)

        if self._order is not None:
            column, desc = self._order
            # None sorts last either way, as it would with NULLS LAST.
            matched = sorted(
                matched,
                key=lambda row: (row.get(column) is None, row.get(column) or ""),
                reverse=desc,
            )

        total = len(matched)
        projected = [dict(r) for r in matched]
        if self._range is not None:
            start, end = self._range
            projected = projected[start : end + 1]
        if self._columns is not None:
            projected = [
                {k: v for k, v in row.items() if k in self._columns}
                for row in projected
            ]
        return _Result(projected, count=total if self._want_count else None)

    def _insert_one(self, payload: dict, rows: list) -> list:
            row = dict(payload)
            row.setdefault("id", str(uuid.uuid4()))
            row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            if self._table == "transfers":
                row.setdefault("requested_at", row["created_at"])
                for field in (
                    "consent_requested_at", "consented_at", "started_at",
                    "completed_at", "failure_code", "failure_detail",
                    "idempotency_key",
                ):
                    row.setdefault(field, None)
            if self._table == "transfer_documents":
                for field in (
                    "sender_checksum", "receiver_checksum", "sender_size_bytes",
                    "receiver_size_bytes", "sent_at", "received_at", "failure_code",
                ):
                    row.setdefault(field, None)
                row = self._reconcile(row)
            if self._table == "transfer_batches":
                row.setdefault("status", "pending")
                row.setdefault("created_count", 0)
                row.setdefault("failed_count", 0)
                for field in ("started_at", "finished_at", "created_by"):
                    row.setdefault(field, None)
            if self._table == "transfer_assignments":
                row.setdefault("claimed_at", row["created_at"])
                for field in ("released_at", "released_by", "release_reason"):
                    row.setdefault(field, None)
            if self._table == "company_domain_verifications":
                row.setdefault("attempts", 0)
                for field in (
                    "company_user_id", "verified_at", "invalidated_at",
                    "invalidation_reason",
                ):
                    row.setdefault(field, None)
            if self._table == "transfer_batch_rows":
                row.setdefault("status", "pending")
                for field in ("transfer_id", "error_code", "error_detail"):
                    row.setdefault(field, None)
            enforce_checks(self._table, row)
            _assert_unique(self._table, row, rows)
            rows.append(row)
            return [row]


class _Result:
    def __init__(self, data: list, count: int | None = None) -> None:
        self.data = data
        self.count = count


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
# Fixtures
# -----------------------------------------------------------------------------

OLD_CO = "11111111-1111-1111-1111-111111111111"
NEW_CO = "22222222-2222-2222-2222-222222222222"
OTHER_CO = "99999999-9999-9999-9999-999999999999"
UNVERIFIED_CO = "88888888-8888-8888-8888-888888888888"

ENDPOINT = "https://hr.newemployer.example/docflow/ingest"

# Stands in for AuthContext.api_key_id, which is what the routers pass as the
# acting identity. audit_log_actor_identified requires it for any non-system
# actor, so omitting it here would (correctly) fail the constraint check.
ACTOR = uuid.UUID("55555555-5555-5555-5555-555555555555")


@pytest.fixture
def db() -> StubClient:
    client = StubClient()
    client.store["companies"] = [
        {"id": OLD_CO, "legal_name": "Old Employer Pvt Ltd", "status": "verified",
         "verified_domain": "oldemployer.example", "hr_system_webhook_url": None},
        {"id": NEW_CO, "legal_name": "New Employer Pvt Ltd", "status": "verified",
         "verified_domain": "newemployer.example", "hr_system_webhook_url": None},
        {"id": OTHER_CO, "legal_name": "Unrelated Ltd", "status": "verified",
         "verified_domain": "unrelated.example", "hr_system_webhook_url": None},
        {"id": UNVERIFIED_CO, "legal_name": "Pending Ltd",
         "status": "pending_verification", "verified_domain": None,
         "hr_system_webhook_url": None},
    ]
    return client


@pytest.fixture
def connector() -> NullConnector:
    return NullConnector()


@pytest.fixture
def service(db: StubClient, connector: NullConnector) -> TransferService:
    return TransferService(db, AuditService(db), connector)


def _employee(**overrides) -> EmployeeReferenceInput:
    data = {"full_name": "Asha Menon", "email": "asha@mail.example"}
    data.update(overrides)
    return EmployeeReferenceInput(**data)


def _payload(**overrides) -> TransferCreateRequest:
    data = {
        "from_company_id": uuid.UUID(OLD_CO),
        "employee": _employee(),
        "requested_documents": ["experience_letter", "form_16"],
        "delivery_endpoint": ENDPOINT,
    }
    data.update(overrides)
    return TransferCreateRequest(**data)


@pytest.fixture(autouse=True)
def _allow_test_endpoint(monkeypatch):
    """Treat the fictional test endpoint as safe without real DNS."""
    import app.core.url_safety as url_safety
    import app.services.transfer_service as transfer_service

    def fake_resolve(url: str, **_kwargs):
        if "internal" in url or "localhost" in url or "169.254" in url:
            raise UnsafeUrlError("Host resolves to a disallowed address.")
        return ["203.0.113.10"]

    monkeypatch.setattr(transfer_service, "resolve_safe_url", fake_resolve)
    return fake_resolve


def _create(service: TransferService, **overrides) -> dict:
    return service.create_transfer(
        payload=_payload(**overrides),
        requesting_company_id=uuid.UUID(NEW_CO),
        actor_id=ACTOR,
    )


def _consent(db: StubClient, transfer_id: str, scope: list[str], **overrides) -> dict:
    row = {
        "id": str(uuid.uuid4()),
        "transfer_id": transfer_id,
        "kind": "grant",
        "scope_documents": scope,
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "supersedes_id": None,
    }
    row.update(overrides)
    db.store["consents"].append(row)
    return row


def _to_consented(db: StubClient, transfer_id: str, scope=None) -> dict:
    grant = _consent(db, transfer_id, scope or ["experience_letter", "form_16"])
    for t in db.store["transfers"]:
        if t["id"] == transfer_id:
            t["status"] = "consented"
    return grant


# =============================================================================
# SSRF guard
# =============================================================================


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/hook",
        "https://localhost/hook",
        "https://169.254.169.254/latest/meta-data/",  # cloud metadata
        "https://10.0.0.5/hook",
        "https://192.168.1.1/hook",
        "https://[::1]/hook",
        "http://example.com/hook",       # not https
        "ftp://example.com/hook",        # not a web scheme
        "https://example.com:22/hook",   # not port 443
        "not-a-url",
    ],
)
def test_unsafe_urls_are_rejected(url: str) -> None:
    """The connector must never be pointed at internal infrastructure."""
    with pytest.raises(UnsafeUrlError):
        resolve_safe_url(url)


def test_public_https_url_resolves() -> None:
    addresses = resolve_safe_url("https://example.com/hook")
    assert addresses


def test_ipv4_mapped_ipv6_loopback_is_rejected() -> None:
    """::ffff:127.0.0.1 is loopback wearing a disguise."""
    import ipaddress

    from app.core.url_safety import _is_disallowed_address

    assert _is_disallowed_address(ipaddress.ip_address("::ffff:127.0.0.1"))


# =============================================================================
# Delivery grants
# =============================================================================


def test_grant_roundtrips() -> None:
    token, grant = issue_grant(
        transfer_id=uuid.UUID(int=1),
        from_company_id=uuid.UUID(OLD_CO),
        to_company_id=uuid.UUID(NEW_CO),
        document_types=["form_16", "experience_letter"],
    )
    decoded = verify_grant(token)

    assert decoded.transfer_id == grant.transfer_id
    # Sorted, so the signed form is canonical.
    assert decoded.document_types == ("experience_letter", "form_16")


def test_tampered_grant_is_rejected() -> None:
    token, _grant = issue_grant(
        transfer_id=uuid.UUID(int=1),
        from_company_id=uuid.UUID(OLD_CO),
        to_company_id=uuid.UUID(NEW_CO),
        document_types=["experience_letter"],
    )
    payload, signature = token.split(".", 1)

    # Payload swapped for one granting a different document set.
    import base64, json

    forged = base64.urlsafe_b64encode(
        json.dumps(
            {**json.loads(base64.urlsafe_b64decode(payload + "==")),
             "docs": ["experience_letter", "salary_slip"]},
            sort_keys=True, separators=(",", ":"),
        ).encode()
    ).decode().rstrip("=")

    with pytest.raises(InvalidGrantError):
        verify_grant(f"{forged}.{signature}")


def test_expired_grant_is_rejected() -> None:
    token, _grant = issue_grant(
        transfer_id=uuid.UUID(int=1),
        from_company_id=uuid.UUID(OLD_CO),
        to_company_id=uuid.UUID(NEW_CO),
        document_types=["experience_letter"],
        ttl_minutes=5,
    )
    import app.core.delivery_grant as dg

    real_now = dg.datetime

    class _Later(real_now):
        @classmethod
        def now(cls, tz=None):
            return real_now.now(tz) + timedelta(minutes=10)

    dg.datetime = _Later
    try:
        with pytest.raises(InvalidGrantError):
            verify_grant(token)
    finally:
        dg.datetime = real_now


def test_garbage_grant_is_rejected() -> None:
    for bad in ["", "nodot", "a.b", "x" * 5000]:
        with pytest.raises(InvalidGrantError):
            verify_grant(bad)


# =============================================================================
# Employee references
# =============================================================================


def test_employee_ref_is_created_with_blind_index(
    service: TransferService, db: StubClient
) -> None:
    from app.core.hashing import email_blind_index

    _create(service)
    employee = db.store["employees_ref"][0]

    assert employee["email_hash"] == email_blind_index("asha@mail.example")
    assert employee["source_company_id"] == OLD_CO
    # Minimal PII only - the schema has no column for anything more.
    assert set(employee) <= {
        "id", "full_name", "email", "email_hash", "phone", "phone_hash",
        "employee_code", "source_company_id", "employment_start",
        "employment_end", "created_at",
    }


def test_employee_ref_is_reused_not_duplicated(
    service: TransferService, db: StubClient
) -> None:
    _create(service, idempotency_key=None)
    _create(service, idempotency_key=None)

    assert len(db.store["employees_ref"]) == 1
    assert len(db.store["transfers"]) == 2


def test_find_or_create_gives_no_enumeration_oracle(
    service: TransferService, db: StubClient
) -> None:
    """The caller cannot tell an existing employee from a new one."""
    first = service.find_or_create_employee_ref(
        source_company_id=uuid.UUID(OLD_CO), employee=_employee()
    )
    second = service.find_or_create_employee_ref(
        source_company_id=uuid.UUID(OLD_CO), employee=_employee()
    )
    # Identical shape in both cases; nothing signals which one existed already.
    assert set(first) == set(second)
    assert first["id"] == second["id"]


def test_same_person_at_different_companies_stays_separate(
    service: TransferService, db: StubClient
) -> None:
    service.find_or_create_employee_ref(
        source_company_id=uuid.UUID(OLD_CO), employee=_employee()
    )
    service.find_or_create_employee_ref(
        source_company_id=uuid.UUID(OTHER_CO), employee=_employee()
    )
    assert len(db.store["employees_ref"]) == 2


# =============================================================================
# Creation
# =============================================================================


def test_created_transfer_starts_in_requested(service: TransferService) -> None:
    transfer = _create(service)
    assert transfer["status"] == "requested"
    assert transfer["to_company_id"] == NEW_CO   # from the credential
    assert transfer["from_company_id"] == OLD_CO


def test_requester_is_always_the_receiving_company(
    service: TransferService, db: StubClient
) -> None:
    """There is no code path that delivers a transfer to a third party."""
    transfer = _create(service)
    assert transfer["to_company_id"] == NEW_CO
    assert transfer["to_company_id"] != transfer["from_company_id"]


def test_cannot_transfer_to_self(service: TransferService) -> None:
    with pytest.raises(CompanyNotEligibleError):
        service.create_transfer(
            payload=_payload(from_company_id=uuid.UUID(NEW_CO)),
            requesting_company_id=uuid.UUID(NEW_CO),
        )


# =============================================================================
# Fulfilment route: webhook, or collection from the portal
# =============================================================================
# delivery_endpoint used to be mandatory, which meant a receiving company with
# no system of its own could not create a request at all - and so could never
# reach the collection path that exists for exactly that company.


def test_a_transfer_can_be_created_without_a_delivery_endpoint(
    service: TransferService,
) -> None:
    created = _create(service, delivery_endpoint=None)
    assert created["id"]
    assert (created.get("metadata") or {}).get("delivery_endpoint") is None


def test_a_malformed_endpoint_is_still_refused(service: TransferService) -> None:
    """Optional means absent is allowed, not that anything goes."""
    with pytest.raises(ValidationError):
        _payload(delivery_endpoint="http://insecure.example/intake")


def test_starting_without_an_endpoint_mints_no_grant(
    service: TransferService, db: StubClient
) -> None:
    """There is nowhere for a grant to authorise delivery TO.

    A capability for real employment documents that cannot be exercised is
    worse than no capability: it reads as authority and does nothing.
    """
    transfer = _create(service, delivery_endpoint=None)
    _to_consented(db, transfer["id"])

    result = service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]),
        company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert result["fulfilment"] == "upload"
    assert result["delivery_grant"] is None
    assert result["grant_expires_at"] is None
    assert result["delivery_endpoint"] is None
    assert result["status"] == "in_progress"


def test_starting_with_an_endpoint_still_mints_a_grant(
    service: TransferService, db: StubClient
) -> None:
    """The existing route is untouched."""
    transfer = _create(service)
    _to_consented(db, transfer["id"])

    result = service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]),
        company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert result["fulfilment"] == "webhook"
    assert result["delivery_grant"]
    assert result["grant_expires_at"] is not None
    assert result["delivery_endpoint"] == ENDPOINT
    decoded = verify_grant(result["delivery_grant"])
    assert decoded.document_types == ("experience_letter", "form_16")


def test_the_upload_route_still_creates_the_document_slots(
    service: TransferService, db: StubClient
) -> None:
    """Those rows are what the upload screen offers, one per consented document."""
    transfer = _create(service, delivery_endpoint=None)
    _to_consented(db, transfer["id"], scope=["experience_letter"])

    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]),
        company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    rows = [
        d for d in db.store["transfer_documents"] if d["transfer_id"] == transfer["id"]
    ]
    assert [d["document_type"] for d in rows] == ["experience_letter"], (
        "slots must match the consented scope, not the requested documents"
    )


def test_the_upload_route_does_not_call_the_connector(
    service: TransferService, db: StubClient, connector: NullConnector
) -> None:
    """There is no endpoint to instruct a push to."""
    db.store["companies"][0]["hr_system_webhook_url"] = "https://hr.old.example/hook"
    transfer = _create(service, delivery_endpoint=None)
    _to_consented(db, transfer["id"])

    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]),
        company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert connector.instructions == [], (
        "the releasing company's system was told to deliver, with no destination"
    )


def test_the_consent_gate_still_applies_without_an_endpoint(
    service: TransferService, db: StubClient
) -> None:
    """Removing the endpoint requirement must not remove the consent one."""
    transfer = _create(service, delivery_endpoint=None)
    for t in db.store["transfers"]:
        if t["id"] == transfer["id"]:
            t["status"] = "consented"

    with pytest.raises(ConsentRequiredError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]),
            company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR,
        )


def test_only_the_releasing_company_may_start_the_upload_route(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service, delivery_endpoint=None)
    _to_consented(db, transfer["id"])

    with pytest.raises(NotATransferPartyError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]),
            company_id=uuid.UUID(NEW_CO),
            actor_id=ACTOR,
        )


def test_cannot_transfer_from_unverified_company(service: TransferService) -> None:
    with pytest.raises(CompanyNotEligibleError):
        service.create_transfer(
            payload=_payload(from_company_id=uuid.UUID(UNVERIFIED_CO)),
            requesting_company_id=uuid.UUID(NEW_CO),
        )


def test_unverified_company_cannot_request_a_transfer(service: TransferService) -> None:
    """The REQUESTING side must be verified too, not only the releasing side.

    Only from_company was checked, so an unverified company could name itself as
    the recipient of another person's employment documents and start the consent
    flow - verification being exactly the control that decides who may receive
    them. The route now carries the gate as well; this covers the service, which
    jobs and scripts reach without passing through a router.
    """
    with pytest.raises(CompanyNotEligibleError):
        service.create_transfer(
            payload=_payload(from_company_id=uuid.UUID(OLD_CO)),
            requesting_company_id=uuid.UUID(UNVERIFIED_CO),
        )


def test_unknown_and_unverified_company_give_the_same_error(
    service: TransferService,
) -> None:
    """So the directory cannot be used to probe registration status."""
    unknown = uuid.uuid4()
    with pytest.raises(CompanyNotEligibleError) as missing:
        service.create_transfer(
            payload=_payload(from_company_id=unknown),
            requesting_company_id=uuid.UUID(NEW_CO),
        )
    with pytest.raises(CompanyNotEligibleError) as unverified:
        service.create_transfer(
            payload=_payload(from_company_id=uuid.UUID(UNVERIFIED_CO)),
            requesting_company_id=uuid.UUID(NEW_CO),
        )
    assert str(missing.value) == str(unverified.value)


def test_unsafe_delivery_endpoint_is_refused_at_creation(
    service: TransferService,
) -> None:
    with pytest.raises(InvalidDeliveryEndpointError):
        service.create_transfer(
            payload=_payload(delivery_endpoint="https://internal.local/ingest"),
            requesting_company_id=uuid.UUID(NEW_CO),
        )


def test_idempotency_key_returns_the_original_transfer(
    service: TransferService, db: StubClient
) -> None:
    first = _create(service, idempotency_key="retry-key-0001")
    second = _create(service, idempotency_key="retry-key-0001")

    assert first["id"] == second["id"]
    assert len(db.store["transfers"]) == 1


# =============================================================================
# Tenant scoping
# =============================================================================


def test_only_parties_can_read_a_transfer(service: TransferService) -> None:
    transfer = _create(service)
    tid = uuid.UUID(transfer["id"])

    for company in (OLD_CO, NEW_CO):
        assert service.get_transfer(transfer_id=tid, company_id=uuid.UUID(company))

    # A stranger gets 404, not 403 - the transfer's existence is not confirmed.
    with pytest.raises(NotFoundError):
        service.get_transfer(transfer_id=tid, company_id=uuid.UUID(OTHER_CO))


def test_list_returns_only_this_companys_transfers(
    service: TransferService, db: StubClient
) -> None:
    _create(service)
    # A transfer between two other companies entirely.
    db.store["transfers"].append(
        {
            "id": str(uuid.uuid4()), "from_company_id": OTHER_CO,
            "to_company_id": OLD_CO, "employee_ref_id": str(uuid.uuid4()),
            "requested_documents": ["form_16"], "status": "requested",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    rows, total = service.list_transfers(company_id=uuid.UUID(NEW_CO))
    assert total == 1
    assert all(
        NEW_CO in (r["from_company_id"], r["to_company_id"]) for r in rows
    )

    # The unrelated company sees only its own.
    rows_other, total_other = service.list_transfers(company_id=uuid.UUID(OTHER_CO))
    assert total_other == 1
    assert rows_other[0]["from_company_id"] == OTHER_CO


def test_list_carries_counterparty_names(
    service: TransferService, db: StubClient
) -> None:
    """Without names the interface can only render a UUID for the other party."""
    _create(service)

    rows, _ = service.list_transfers(company_id=uuid.UUID(NEW_CO))
    assert rows[0]["from_company_name"] == "Old Employer Pvt Ltd"
    assert rows[0]["to_company_name"] == "New Employer Pvt Ltd"


def test_list_reports_real_consent_state(
    service: TransferService, db: StubClient
) -> None:
    """A list that defaults has_active_consent to False reads as a fact, not a gap.

    The narrowed scope is asserted too: a receiving company that believes it is
    owed three documents when the employee approved one has been misinformed by
    the screen it trusts most.
    """
    transfer = _create(service)
    assert service.list_transfers(company_id=uuid.UUID(NEW_CO))[0][0][
        "has_active_consent"
    ] is False

    _to_consented(db, transfer["id"], scope=["experience_letter"])

    rows, _ = service.list_transfers(company_id=uuid.UUID(NEW_CO))
    assert rows[0]["has_active_consent"] is True
    assert rows[0]["consented_scope"] == ["experience_letter"]


def test_list_consent_state_follows_withdrawal_and_expiry(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    grant = _to_consented(db, transfer["id"])
    db.store["consents"].append(
        {"id": str(uuid.uuid4()), "transfer_id": transfer["id"],
         "kind": "withdrawal", "supersedes_id": grant["id"],
         "scope_documents": grant["scope_documents"], "expires_at": None}
    )
    rows, _ = service.list_transfers(company_id=uuid.UUID(NEW_CO))
    assert rows[0]["has_active_consent"] is False
    assert rows[0]["consented_scope"] == []

    # Same question for a lapsed grant, and for one whose expiry cannot be read
    # at all - an unparseable timestamp is not evidence of consent.
    db.store["consents"] = []
    _to_consented(db, transfer["id"])
    db.store["consents"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(days=1)
    ).isoformat()
    assert service.list_transfers(company_id=uuid.UUID(NEW_CO))[0][0][
        "has_active_consent"
    ] is False

    db.store["consents"][0]["expires_at"] = "not-a-timestamp"
    assert service.list_transfers(company_id=uuid.UUID(NEW_CO))[0][0][
        "has_active_consent"
    ] is False


def test_list_does_not_leak_another_transfers_consent(
    service: TransferService, db: StubClient
) -> None:
    """The batched consent query is filtered by the page's own transfer ids."""
    mine = _create(service)
    theirs = str(uuid.uuid4())
    db.store["transfers"].append(
        {
            "id": theirs, "from_company_id": OTHER_CO, "to_company_id": OLD_CO,
            "employee_ref_id": str(uuid.uuid4()),
            "requested_documents": ["form_16"], "status": "consented",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    _to_consented(db, theirs)

    rows, _ = service.list_transfers(company_id=uuid.UUID(NEW_CO))
    assert [r["id"] for r in rows] == [mine["id"]]
    assert rows[0]["has_active_consent"] is False


def test_detail_view_carries_counterparty_names(service: TransferService) -> None:
    transfer = _create(service)
    detail = service.get_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(NEW_CO)
    )
    assert detail["from_company_name"] == "Old Employer Pvt Ltd"
    assert detail["to_company_name"] == "New Employer Pvt Ltd"


def test_detail_view_omits_employee_contact_details(
    service: TransferService,
) -> None:
    transfer = _create(service)
    detail = service.get_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(NEW_CO)
    )
    assert "email" not in detail["employee"]
    assert "phone" not in detail["employee"]


# =============================================================================
# The consent gate
# =============================================================================


def test_cannot_start_without_consent(service: TransferService, db: StubClient) -> None:
    transfer = _create(service)
    # Force the status without writing consent, simulating a bug elsewhere.
    db.store["transfers"][0]["status"] = "consented"

    with pytest.raises(ConsentRequiredError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR,
        )
    # And nothing was minted or advanced.
    assert db.store["transfers"][0]["status"] == "consented"
    assert db.store["transfer_documents"] == []


def test_cannot_start_with_withdrawn_consent(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    grant = _to_consented(db, transfer["id"])
    db.store["consents"].append(
        {"id": str(uuid.uuid4()), "transfer_id": transfer["id"],
         "kind": "withdrawal", "supersedes_id": grant["id"],
         "scope_documents": grant["scope_documents"], "expires_at": None}
    )

    with pytest.raises(ConsentRequiredError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR,
        )


def test_cannot_start_with_expired_consent(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    db.store["consents"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(days=1)
    ).isoformat()

    with pytest.raises(ConsentRequiredError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR,
        )


def test_unparseable_consent_expiry_fails_closed(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    db.store["consents"][0]["expires_at"] = "not-a-timestamp"

    with pytest.raises(ConsentRequiredError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR,
        )


def test_grant_authorises_only_the_consented_subset(
    service: TransferService, db: StubClient
) -> None:
    """The employee narrowed the scope; the grant must narrow with it."""
    transfer = _create(service)  # requested: experience_letter + form_16
    _to_consented(db, transfer["id"], scope=["experience_letter"])

    result = service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert result["authorised_documents"] == ["experience_letter"]
    decoded = verify_grant(result["delivery_grant"])
    assert decoded.document_types == ("experience_letter",)
    assert "form_16" not in decoded.document_types


# =============================================================================
# Lifecycle and roles
# =============================================================================


def test_only_the_releasing_company_can_start(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])

    # The receiving company holds no documents, so it cannot start.
    with pytest.raises(NotATransferPartyError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(NEW_CO),
            actor_id=ACTOR,
        )
    # A stranger does not even learn the transfer exists.
    with pytest.raises(NotFoundError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OTHER_CO)
        )


def test_start_requires_consented_status(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _consent(db, transfer["id"], ["experience_letter"])  # consent, but status is 'requested'

    with pytest.raises(TransferStateError):
        service.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR,
        )


def test_start_advances_status_and_creates_pending_receipts(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])

    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert db.store["transfers"][0]["status"] == "in_progress"
    assert len(db.store["transfer_documents"]) == 2
    assert all(d["status"] == "pending" for d in db.store["transfer_documents"])


def test_only_the_releasing_company_can_complete(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    with pytest.raises(NotATransferPartyError):
        service.complete_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(NEW_CO),
            actor_id=ACTOR,
        )

    service.complete_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )
    assert db.store["transfers"][0]["status"] == "completed"


def test_in_progress_transfer_cannot_be_cancelled(
    service: TransferService, db: StubClient
) -> None:
    """Matches the state machine in migration 0004 - no in_progress -> cancelled."""
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    with pytest.raises(TransferStateError):
        service.cancel_transfer(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(NEW_CO),
            actor_id=ACTOR,
        )


def test_either_party_may_cancel_before_execution(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    service.cancel_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(NEW_CO),
        actor_id=ACTOR,
    )
    assert db.store["transfers"][0]["status"] == "cancelled"


def test_completed_transfer_cannot_be_failed(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )
    service.complete_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    with pytest.raises(TransferStateError):
        service.fail_transfer(
            transfer_id=uuid.UUID(transfer["id"]),
            company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR,
            failure_code="too_late",
        )


# =============================================================================
# Receipts - metadata only
# =============================================================================


def _started(service, db) -> str:
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )
    return transfer["id"]


def test_matching_checksums_confirm_the_document(
    service: TransferService, db: StubClient
) -> None:
    tid = _started(service, db)
    checksum = "a" * 64

    service.record_receipts(
        transfer_id=uuid.UUID(tid), company_id=uuid.UUID(OLD_CO), actor_id=ACTOR,
        receipts=[DocumentReceiptInput(
            document_type="experience_letter", checksum=checksum, size_bytes=1024)],
    )
    service.record_receipts(
        transfer_id=uuid.UUID(tid), company_id=uuid.UUID(NEW_CO), actor_id=ACTOR,
        receipts=[DocumentReceiptInput(
            document_type="experience_letter", checksum=checksum, size_bytes=1024)],
    )

    doc = next(
        d for d in db.store["transfer_documents"]
        if d["document_type"] == "experience_letter"
    )
    assert doc["status"] == "confirmed"


def test_differing_checksums_are_flagged_as_mismatched(
    service: TransferService, db: StubClient
) -> None:
    """The document delivered is not the document sent - this must be loud."""
    tid = _started(service, db)

    service.record_receipts(
        transfer_id=uuid.UUID(tid), company_id=uuid.UUID(OLD_CO), actor_id=ACTOR,
        receipts=[DocumentReceiptInput(
            document_type="form_16", checksum="a" * 64, size_bytes=2048)],
    )
    service.record_receipts(
        transfer_id=uuid.UUID(tid), company_id=uuid.UUID(NEW_CO), actor_id=ACTOR,
        receipts=[DocumentReceiptInput(
            document_type="form_16", checksum="b" * 64, size_bytes=2048)],
    )

    doc = next(d for d in db.store["transfer_documents"] if d["document_type"] == "form_16")
    assert doc["status"] == "mismatched"
    assert any(
        e["action"] == "transfer.checksum_mismatch" for e in db.store["audit_log"]
    )


def test_a_company_cannot_write_the_other_sides_receipt(
    service: TransferService, db: StubClient
) -> None:
    """Otherwise one party could fake agreement with itself."""
    tid = _started(service, db)

    service.record_receipts(
        transfer_id=uuid.UUID(tid), company_id=uuid.UUID(OLD_CO), actor_id=ACTOR,
        receipts=[DocumentReceiptInput(
            document_type="form_16", checksum="c" * 64, size_bytes=100)],
    )
    doc = next(d for d in db.store["transfer_documents"] if d["document_type"] == "form_16")

    assert doc["sender_checksum"] == "c" * 64
    assert doc["receiver_checksum"] is None   # the sender could not write it
    assert doc["status"] == "delivered"       # not 'confirmed'


def test_receipt_outside_consented_scope_is_refused(
    service: TransferService, db: StubClient
) -> None:
    """A document was sent that the employee never authorised."""
    transfer = _create(service)
    _to_consented(db, transfer["id"], scope=["experience_letter"])
    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    with pytest.raises(DocumentScopeError):
        service.record_receipts(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR, receipts=[DocumentReceiptInput(
                document_type="form_16", checksum="d" * 64, size_bytes=100)],
        )


def test_receipts_rejected_before_transfer_starts(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)

    with pytest.raises(TransferStateError):
        service.record_receipts(
            transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
            actor_id=ACTOR, receipts=[DocumentReceiptInput(
                document_type="form_16", checksum="e" * 64, size_bytes=100)],
        )


def test_receipt_schema_has_no_field_for_document_content() -> None:
    """The API cannot accept a document even if a caller tries to send one."""
    fields = set(DocumentReceiptInput.model_fields)
    assert fields == {"document_type", "checksum", "size_bytes"}

    with pytest.raises(Exception):
        DocumentReceiptInput(
            document_type="form_16", checksum="f" * 64, size_bytes=10,
            content="JVBERi0xLjQK...",   # extra="forbid" rejects this
        )


def test_no_document_content_is_ever_stored(
    service: TransferService, db: StubClient
) -> None:
    """The whole platform promise, asserted against every stored row."""
    tid = _started(service, db)
    service.record_receipts(
        transfer_id=uuid.UUID(tid), company_id=uuid.UUID(OLD_CO), actor_id=ACTOR,
        receipts=[DocumentReceiptInput(
            document_type="form_16", checksum="a" * 64, size_bytes=2048)],
    )

    for table in db.store.values():
        for row in table:
            for key in row:
                assert key not in {"content", "body", "file", "document", "bytes",
                                   "base64", "download_url", "file_url"}


# =============================================================================
# Connector
# =============================================================================


def test_connector_is_called_when_a_webhook_is_registered(
    service: TransferService, db: StubClient, connector: NullConnector
) -> None:
    db.store["companies"][0]["hr_system_webhook_url"] = "https://hr.old.example/hook"
    transfer = _create(service)
    _to_consented(db, transfer["id"])

    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert len(connector.instructions) == 1
    assert connector.instructions[0]["transfer_id"] == transfer["id"]


def test_connector_record_never_holds_the_delivery_grant(
    service: TransferService, db: StubClient, connector: NullConnector
) -> None:
    """A debug dump of the connector must not leak a live capability."""
    db.store["companies"][0]["hr_system_webhook_url"] = "https://hr.old.example/hook"
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    result = service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert result["delivery_grant"] not in str(connector.instructions)


def test_delivery_grant_is_never_written_to_the_audit_log(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    result = service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    assert result["delivery_grant"] not in str(db.store["audit_log"])


# =============================================================================
# Directory
# =============================================================================


def test_directory_lists_only_verified_companies(service: TransferService) -> None:
    results = service.lookup_companies(domain="oldemployer.example", name=None)
    assert len(results) == 1
    assert results[0]["legal_name"] == "Old Employer Pvt Ltd"
    # Only three fields - no contact details, identifiers, or webhook URL.
    assert set(results[0]) == {"id", "legal_name", "verified_domain"}


def test_directory_does_not_expose_unverified_companies(
    service: TransferService,
) -> None:
    assert service.lookup_companies(domain=None, name="Pending") == []


def test_directory_refuses_to_be_walked(service: TransferService) -> None:
    """Short prefixes would let the whole directory be enumerated."""
    assert service.lookup_companies(domain=None, name="Ol") == []
    assert service.lookup_companies(domain=None, name=None) == []


# =============================================================================
# Audit
# =============================================================================


def test_lifecycle_is_fully_audited(
    service: TransferService, db: StubClient
) -> None:
    transfer = _create(service)
    _to_consented(db, transfer["id"])
    service.start_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )
    service.record_receipts(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
        receipts=[DocumentReceiptInput(
            document_type="form_16", checksum="a" * 64, size_bytes=10)],
    )
    service.complete_transfer(
        transfer_id=uuid.UUID(transfer["id"]), company_id=uuid.UUID(OLD_CO),
        actor_id=ACTOR,
    )

    actions = [e["action"] for e in db.store["audit_log"]]
    for expected in (
        "transfer.created", "transfer.started",
        "transfer.receipt_filed", "transfer.completed",
    ):
        assert expected in actions


def test_audit_never_records_employee_pii(
    service: TransferService, db: StubClient
) -> None:
    _create(service)
    serialized = str(db.store["audit_log"])

    assert "asha@mail.example" not in serialized
    assert "Asha Menon" not in serialized
