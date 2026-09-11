"""Session, login, and admin verification tests.

The stub enforces the CHECK constraints from migration 0012 via schema_rules, so
a row the real database would refuse fails here too.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.schema_rules import enforce as enforce_checks

from app.core.hashing import hash_secret
from app.core.sessions import (
    InvalidSessionError,
    issue_session,
    read_session,
)
from app.services.admin_service import (
    AdminService,
    InvalidDecisionError,
    ReasonRequiredError,
)
from app.services.audit_service import AuditService
from app.services.user_service import (
    AccountDisabledError,
    AccountLockedError,
    DuplicateUserError,
    InvalidCredentialsError,
    UserService,
    scopes_for_role,
)


# -----------------------------------------------------------------------------
# Stub
# -----------------------------------------------------------------------------


class _Query:
    def __init__(self, store: dict, table: str) -> None:
        self._store, self._table = store, table
        self._filters: list[tuple[str, object]] = []
        self._op = "select"
        self._payload: dict = {}
        self._limit: int | None = None
        self._range: tuple[int, int] | None = None
        self._want_count = False

    def select(self, columns: str = "*", *_a, count: str | None = None, **_k):
        self._op = "select"
        self._want_count = count == "exact"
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

    def range(self, start: int, end: int):
        self._range = (start, end)
        return self

    def limit(self, count: int | None = None, *_a, **_k):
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
            if self._table in ("company_users", "platform_admins"):
                row.setdefault("failed_attempts", 0)
                row.setdefault("locked_until", None)
                row.setdefault("disabled_at", None)
                row.setdefault("last_login_at", None)
            if self._table == "company_verification_decisions":
                row.setdefault("decided_at", datetime.now(timezone.utc).isoformat())
                row.setdefault("reason", None)
                row.setdefault("evidence", {})
            # Unique email, as the real unique index enforces.
            if self._table in ("company_users", "platform_admins"):
                if any(r.get("email") == row.get("email") for r in rows):
                    raise RuntimeError("23505 duplicate key")
            enforce_checks(self._table, row)
            rows.append(row)
            return _Result([row])

        matched = [r for r in rows if self._matches(r)]

        if self._op == "update":
            if self._table == "company_verification_decisions":
                raise RuntimeError("append-only")
            for row in matched:
                enforce_checks(self._table, {**row, **self._payload})
                row.update(self._payload)
            return _Result(matched)

        if self._op == "delete":
            for row in matched:
                rows.remove(row)
            return _Result(matched)

        total = len(matched)
        out = [dict(r) for r in matched]
        if self._range:
            out = out[self._range[0] : self._range[1] + 1]
        elif self._limit is not None:
            out = out[: self._limit]
        return _Result(out, count=total if self._want_count else None)


class _Result:
    def __init__(self, data, count=None) -> None:
        self.data, self.count = data, count


class StubClient:
    def __init__(self) -> None:
        self.store: dict[str, list[dict]] = {
            "companies": [], "company_users": [], "platform_admins": [],
            "company_verification_decisions": [], "audit_log": [],
        }

    def table(self, name: str) -> _Query:
        return _Query(self.store, name)


COMPANY = "11111111-1111-1111-1111-111111111111"
# Meets the shared policy: length, upper, lower, digit, symbol.
PASSWORD = "Str0ng-Passw0rd!"


@pytest.fixture
def db() -> StubClient:
    client = StubClient()
    client.store["companies"] = [{
        "id": COMPANY, "legal_name": "Acme Pvt Ltd", "status": "pending_verification",
        "verified_at": None, "contact_email": "hr@acme.example",
        "status_reason": None, "created_at": datetime.now(timezone.utc).isoformat(),
        "cin": None, "pan": None, "gstin": None, "contact_phone": None,
        "verified_domain": None,
    }]
    return client


@pytest.fixture
def users(db: StubClient) -> UserService:
    return UserService(db)


@pytest.fixture
def admin_service(db: StubClient) -> AdminService:
    return AdminService(db, AuditService(db))


def _user(users: UserService, email="person@acme.example", role="member") -> dict:
    return users.create_company_user(
        company_id=uuid.UUID(COMPANY), email=email,
        full_name="A Person", password=PASSWORD, role=role,
    )


# =============================================================================
# Session tokens
# =============================================================================


def test_session_roundtrips() -> None:
    token, claims = issue_session(
        kind="company_user", subject_id=uuid.UUID(int=1),
        company_id=uuid.UUID(COMPANY), role="admin",
    )
    decoded = read_session(token, expect="company_user")
    assert decoded.subject_id == claims.subject_id
    assert str(decoded.company_id) == COMPANY
    assert decoded.role == "admin"


def test_admin_token_cannot_satisfy_a_company_session() -> None:
    """The two credential types must not be interchangeable."""
    token, _ = issue_session(kind="platform_admin", subject_id=uuid.UUID(int=2))
    with pytest.raises(InvalidSessionError):
        read_session(token, expect="company_user")


def test_company_token_cannot_satisfy_an_admin_session() -> None:
    token, _ = issue_session(
        kind="company_user", subject_id=uuid.UUID(int=1),
        company_id=uuid.UUID(COMPANY), role="owner",
    )
    with pytest.raises(InvalidSessionError):
        read_session(token, expect="platform_admin")


def test_tampered_token_is_rejected() -> None:
    token, _ = issue_session(
        kind="company_user", subject_id=uuid.UUID(int=1),
        company_id=uuid.UUID(COMPANY), role="member",
    )
    header, payload, signature = token.split(".")
    forged = f"{header}.{payload}.{'A' * len(signature)}"
    with pytest.raises(InvalidSessionError):
        read_session(forged, expect="company_user")


def test_expired_token_is_rejected(monkeypatch) -> None:
    import app.core.sessions as sessions_module

    monkeypatch.setattr(sessions_module.settings, "SESSION_EXPIRE_MINUTES", 5)
    token, _ = issue_session(
        kind="company_user", subject_id=uuid.UUID(int=1),
        company_id=uuid.UUID(COMPANY), role="member",
    )

    real = sessions_module.datetime

    class _Later(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(minutes=10)

    # jwt validates exp against real wall time, so shift the clock jwt sees.
    import jwt as jwt_module

    original_decode = jwt_module.decode

    def decode_in_the_future(*args, **kwargs):
        kwargs.setdefault("leeway", -600)
        return original_decode(*args, **kwargs)

    monkeypatch.setattr(jwt_module, "decode", decode_in_the_future)
    with pytest.raises(InvalidSessionError):
        read_session(token, expect="company_user")


def test_garbage_tokens_are_rejected() -> None:
    for bad in ["", "not-a-token", "a.b.c", "x" * 5000]:
        with pytest.raises(InvalidSessionError):
            read_session(bad, expect="company_user")


def test_cookie_attributes_are_hardened() -> None:
    from app.core.sessions import cookie_settings

    attrs = cookie_settings("company_user")
    assert attrs["httponly"] is True       # script cannot read it
    assert attrs["samesite"] == "strict"   # not attached cross-site


# =============================================================================
# Password sign-in
# =============================================================================


def test_user_can_sign_in(users: UserService) -> None:
    _user(users)
    authed = users.authenticate_company_user(
        email="person@acme.example", password=PASSWORD
    )
    assert authed.email == "person@acme.example"
    assert str(authed.company_id) == COMPANY


def test_password_is_stored_as_argon2_only(users: UserService, db: StubClient) -> None:
    _user(users)
    stored = db.store["company_users"][0]
    assert stored["password_hash"].startswith("$argon2")
    assert PASSWORD not in str(stored)


def test_wrong_password_and_unknown_account_are_indistinguishable(
    users: UserService,
) -> None:
    """Otherwise the form becomes a way to enumerate who has an account."""
    _user(users)

    with pytest.raises(InvalidCredentialsError) as wrong:
        users.authenticate_company_user(
            email="person@acme.example", password="wrong-but-long-enough"
        )
    with pytest.raises(InvalidCredentialsError) as missing:
        users.authenticate_company_user(
            email="nobody@acme.example", password=PASSWORD
        )

    assert str(wrong.value) == str(missing.value)


def test_repeated_failures_lock_the_account(users: UserService, db: StubClient) -> None:
    from app.core.config import settings

    _user(users)
    for _ in range(settings.LOGIN_MAX_ATTEMPTS):
        with pytest.raises(InvalidCredentialsError):
            users.authenticate_company_user(
                email="person@acme.example", password="wrong-but-long-enough"
            )

    # Even the CORRECT password is refused while the lock stands.
    with pytest.raises(AccountLockedError):
        users.authenticate_company_user(
            email="person@acme.example", password=PASSWORD
        )


def test_lockout_is_temporary_not_permanent(users: UserService, db: StubClient) -> None:
    """A permanent lock triggered by an attacker would be a denial of service."""
    from app.core.config import settings

    _user(users)
    for _ in range(settings.LOGIN_MAX_ATTEMPTS):
        with pytest.raises(InvalidCredentialsError):
            users.authenticate_company_user(
                email="person@acme.example", password="wrong-but-long-enough"
            )

    # Wind the lock into the past, as time would.
    db.store["company_users"][0]["locked_until"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()

    assert users.authenticate_company_user(
        email="person@acme.example", password=PASSWORD
    )


def test_successful_sign_in_clears_failed_attempts(
    users: UserService, db: StubClient
) -> None:
    _user(users)
    with pytest.raises(InvalidCredentialsError):
        users.authenticate_company_user(
            email="person@acme.example", password="wrong-but-long-enough"
        )
    assert db.store["company_users"][0]["failed_attempts"] == 1

    users.authenticate_company_user(email="person@acme.example", password=PASSWORD)
    assert db.store["company_users"][0]["failed_attempts"] == 0


def test_disabled_account_cannot_sign_in(users: UserService, db: StubClient) -> None:
    _user(users)
    db.store["company_users"][0]["disabled_at"] = datetime.now(timezone.utc).isoformat()

    with pytest.raises(AccountDisabledError):
        users.authenticate_company_user(
            email="person@acme.example", password=PASSWORD
        )


def test_disabled_account_cannot_be_loaded_for_a_session(
    users: UserService, db: StubClient
) -> None:
    """A live session must stop working as soon as the account is disabled."""
    user = _user(users)
    assert users.load_company_user(uuid.UUID(user["id"])) is not None

    db.store["company_users"][0]["disabled_at"] = datetime.now(timezone.utc).isoformat()
    assert users.load_company_user(uuid.UUID(user["id"])) is None


def test_duplicate_email_is_refused(users: UserService) -> None:
    _user(users)
    with pytest.raises(DuplicateUserError):
        _user(users)


def test_short_passwords_are_refused(users: UserService) -> None:
    from app.core.exceptions import DocFlowError

    with pytest.raises(DocFlowError):
        users.create_company_user(
            company_id=uuid.UUID(COMPANY), email="short@acme.example",
            full_name="Person", password="tooshort",
        )


def test_roles_map_to_expected_scopes() -> None:
    assert "keys:manage" in scopes_for_role("owner")
    assert "keys:manage" not in scopes_for_role("member")
    assert "audit:read" not in scopes_for_role("member")
    # An unknown role grants nothing, rather than defaulting open.
    assert scopes_for_role("nonsense") == frozenset()


# =============================================================================
# Admin verification
# =============================================================================


def _admin(users: UserService) -> dict:
    return users.create_platform_admin(
        email="ops@docflow.example", full_name="Ops Person", password=PASSWORD
    )


def test_approving_verifies_the_company(
    admin_service: AdminService, users: UserService, db: StubClient
) -> None:
    admin = _admin(users)
    result = admin_service.decide(
        company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
        decision="approved",
    )

    assert result["status"] == "verified"
    company = db.store["companies"][0]
    assert company["status"] == "verified"
    # companies_verified_consistency ties the two together.
    assert company["verified_at"] is not None


def test_rejection_without_a_reason_is_refused(
    admin_service: AdminService, users: UserService
) -> None:
    """A refusal that cannot be explained is not reviewable."""
    admin = _admin(users)
    with pytest.raises(ReasonRequiredError):
        admin_service.decide(
            company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
            decision="rejected",
        )
    with pytest.raises(ReasonRequiredError):
        admin_service.decide(
            company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
            decision="rejected", reason="no",   # too short to be a reason
        )


def test_rejection_with_a_reason_is_recorded(
    admin_service: AdminService, users: UserService, db: StubClient
) -> None:
    admin = _admin(users)
    admin_service.decide(
        company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
        decision="rejected", reason="CIN does not match MCA records.",
    )

    assert db.store["companies"][0]["status"] == "deactivated"
    decision = db.store["company_verification_decisions"][0]
    assert decision["decision"] == "rejected"
    assert decision["admin_id"] == admin["id"]
    assert "MCA" in decision["reason"]


def test_every_decision_names_the_admin(
    admin_service: AdminService, users: UserService, db: StubClient
) -> None:
    admin = _admin(users)
    admin_service.decide(
        company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
        decision="approved",
    )
    assert db.store["company_verification_decisions"][0]["admin_id"] == admin["id"]


def test_decision_is_written_to_the_audit_chain(
    admin_service: AdminService, users: UserService, db: StubClient
) -> None:
    admin = _admin(users)
    admin_service.decide(
        company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
        decision="approved",
    )
    actions = [e["action"] for e in db.store["audit_log"]]
    assert "company.approved" in actions


def test_illegal_transitions_are_refused(
    admin_service: AdminService, users: UserService, db: StubClient
) -> None:
    admin = _admin(users)
    admin_service.decide(
        company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
        decision="approved",
    )

    # Already verified: approving again is not a meaningful decision.
    with pytest.raises(InvalidDecisionError):
        admin_service.decide(
            company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
            decision="approved",
        )
    # A verified company cannot be "rejected"; it is suspended instead.
    with pytest.raises(InvalidDecisionError):
        admin_service.decide(
            company_id=uuid.UUID(COMPANY), admin_id=uuid.UUID(admin["id"]),
            decision="rejected", reason="Changed our minds about this company.",
        )


def test_suspend_then_reinstate(
    admin_service: AdminService, users: UserService, db: StubClient
) -> None:
    admin = _admin(users)
    aid = uuid.UUID(admin["id"])
    admin_service.decide(company_id=uuid.UUID(COMPANY), admin_id=aid, decision="approved")
    admin_service.decide(
        company_id=uuid.UUID(COMPANY), admin_id=aid, decision="suspended",
        reason="Under investigation for misuse of the API.",
    )
    assert db.store["companies"][0]["status"] == "suspended"
    assert db.store["companies"][0]["verified_at"] is None

    admin_service.decide(
        company_id=uuid.UUID(COMPANY), admin_id=aid, decision="reinstated"
    )
    assert db.store["companies"][0]["status"] == "verified"
    assert len(db.store["company_verification_decisions"]) == 3


def test_review_list_defaults_to_pending(admin_service: AdminService) -> None:
    rows, total = admin_service.list_companies(status="pending_verification")
    assert total == 1
    assert rows[0]["status"] == "pending_verification"


def test_review_payload_omits_the_webhook_url(
    admin_service: AdminService, db: StubClient
) -> None:
    """A review payload must not carry integration credentials."""
    db.store["companies"][0]["hr_system_webhook_url"] = "https://hr.acme.example/hook"
    company = admin_service.get_company(uuid.UUID(COMPANY))
    assert "hr_system_webhook_url" not in company
