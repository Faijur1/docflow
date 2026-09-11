"""Password reset tests.

The stub enforces the CHECK constraints from migration 0013 through
schema_rules, and models the single-live-token unique index, so a row the real
database would refuse fails here too.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.schema_rules import enforce as enforce_checks

from app.core.otp import hash_consent_token
from app.services.audit_service import AuditService
from app.services.password_reset_service import (
    InvalidResetTokenError,
    PasswordResetService,
    WeakPasswordError,
)
from app.services.user_service import InvalidCredentialsError, UserService


class _Query:
    def __init__(self, store: dict, table: str) -> None:
        self._store, self._table = store, table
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
            if self._table == "password_reset_tokens":
                row.setdefault("consumed_at", None)
                row.setdefault("invalidated_at", None)
                row.setdefault("invalidation_reason", None)
                row.setdefault("company_user_id", None)
                row.setdefault("platform_admin_id", None)
                # prt_one_live_per_* partial unique indexes.
                for col in ("company_user_id", "platform_admin_id"):
                    if row.get(col) and any(
                        r.get(col) == row[col]
                        and r.get("consumed_at") is None
                        and r.get("invalidated_at") is None
                        for r in rows
                    ):
                        raise RuntimeError("23505 duplicate: one live token per account")
            if self._table in ("company_users", "platform_admins"):
                row.setdefault("failed_attempts", 0)
                row.setdefault("locked_until", None)
                row.setdefault("disabled_at", None)
                row.setdefault("sessions_valid_from", None)
            enforce_checks(self._table, row)
            rows.append(row)
            return _Result([row])

        matched = [r for r in rows if self._matches(r)]

        if self._op == "update":
            for row in matched:
                enforce_checks(self._table, {**row, **self._payload})
                row.update(self._payload)
            return _Result(matched)

        if self._op == "delete":
            for row in matched:
                rows.remove(row)
            return _Result(matched)

        out = [dict(r) for r in matched]
        if self._limit is not None:
            out = out[: self._limit]
        return _Result(out)


class _Result:
    def __init__(self, data, count=None) -> None:
        self.data, self.count = data, count


class StubClient:
    def __init__(self) -> None:
        self.store: dict[str, list[dict]] = {
            "companies": [], "company_users": [], "platform_admins": [],
            "password_reset_tokens": [], "audit_log": [],
        }

    def table(self, name: str) -> _Query:
        return _Query(self.store, name)


COMPANY = "11111111-1111-1111-1111-111111111111"
OLD_PASSWORD = "Old-Passw0rd-Here!"
NEW_PASSWORD = "Brand-New-P4ssword!"


@pytest.fixture
def db() -> StubClient:
    client = StubClient()
    client.store["companies"] = [{
        "id": COMPANY, "legal_name": "Acme Pvt Ltd", "status": "verified",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "contact_email": "hr@acme.example",
    }]
    return client


@pytest.fixture
def users(db: StubClient) -> UserService:
    return UserService(db)


@pytest.fixture
def service(db: StubClient) -> PasswordResetService:
    return PasswordResetService(db, AuditService(db))


def _user(users: UserService, email="person@acme.example") -> dict:
    return users.create_company_user(
        company_id=uuid.UUID(COMPANY), email=email,
        full_name="A Person", password=OLD_PASSWORD, role="owner",
    )


def _admin(users: UserService, email="ops@docflow.example") -> dict:
    return users.create_platform_admin(
        email=email, full_name="Ops Person", password=OLD_PASSWORD
    )


def _token_from(pending) -> str:
    return pending.reset_url.rsplit("/", 1)[1]


# =============================================================================
# Enumeration resistance
# =============================================================================


def test_unknown_address_returns_nothing_and_writes_nothing(
    service: PasswordResetService, db: StubClient
) -> None:
    result = service.request_reset(email="nobody@nowhere.example")

    assert result is None
    assert db.store["password_reset_tokens"] == []


def test_known_and_unknown_addresses_are_both_handled_without_raising(
    service: PasswordResetService, users: UserService
) -> None:
    """The caller must be able to answer identically, so neither path raises."""
    _user(users)
    assert service.request_reset(email="person@acme.example") is not None
    assert service.request_reset(email="nobody@nowhere.example") is None


def test_disabled_account_gets_no_reset_link(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    db.store["company_users"][0]["disabled_at"] = datetime.now(timezone.utc).isoformat()

    assert service.request_reset(email="person@acme.example") is None
    assert db.store["password_reset_tokens"] == []


# =============================================================================
# Token handling
# =============================================================================


def test_token_is_stored_only_as_a_hash(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    pending = service.request_reset(email="person@acme.example")
    plaintext = _token_from(pending)

    stored = db.store["password_reset_tokens"][0]
    assert plaintext not in str(stored)
    assert stored["token_hash"] == hash_consent_token(plaintext)
    assert len(stored["token_hash"]) == 64


def test_requesting_again_invalidates_the_previous_link(
    service: PasswordResetService, users: UserService
) -> None:
    _user(users)
    first = _token_from(service.request_reset(email="person@acme.example"))
    second = _token_from(service.request_reset(email="person@acme.example"))

    with pytest.raises(InvalidResetTokenError):
        service.check_token(first)
    assert service.check_token(second) == "company_user"


def test_token_is_single_use(
    service: PasswordResetService, users: UserService
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))

    service.complete_reset(presented=token, new_password=NEW_PASSWORD)
    with pytest.raises(InvalidResetTokenError):
        service.complete_reset(presented=token, new_password="Another-P4ssword!")


def test_expired_token_is_refused(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))
    db.store["password_reset_tokens"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()

    with pytest.raises(InvalidResetTokenError):
        service.complete_reset(presented=token, new_password=NEW_PASSWORD)


def test_unparseable_expiry_fails_closed(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))
    db.store["password_reset_tokens"][0]["expires_at"] = "not-a-timestamp"

    with pytest.raises(InvalidResetTokenError):
        service.check_token(token)


def test_unknown_token_is_refused(service: PasswordResetService) -> None:
    with pytest.raises(InvalidResetTokenError):
        service.check_token("a" * 43)


def test_every_bad_token_gives_the_same_message(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    """A reset token is what an attacker guesses, so the failures must not differ."""
    _user(users)
    used = _token_from(service.request_reset(email="person@acme.example"))
    service.complete_reset(presented=used, new_password=NEW_PASSWORD)

    messages = set()
    for bad in [used, "a" * 43, ""]:
        try:
            service.check_token(bad)
        except InvalidResetTokenError as exc:
            messages.add(str(exc))
    assert len(messages) == 1


def test_account_disabled_after_the_link_was_sent(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))
    db.store["company_users"][0]["disabled_at"] = datetime.now(timezone.utc).isoformat()

    with pytest.raises(InvalidResetTokenError):
        service.complete_reset(presented=token, new_password=NEW_PASSWORD)


# =============================================================================
# Completing the reset
# =============================================================================


def test_reset_changes_the_password(
    service: PasswordResetService, users: UserService
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))
    service.complete_reset(presented=token, new_password=NEW_PASSWORD)

    # The old password no longer works; the new one does.
    with pytest.raises(InvalidCredentialsError):
        users.authenticate_company_user(
            email="person@acme.example", password=OLD_PASSWORD
        )
    assert users.authenticate_company_user(
        email="person@acme.example", password=NEW_PASSWORD
    )


def test_new_password_is_stored_only_as_argon2(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))
    service.complete_reset(presented=token, new_password=NEW_PASSWORD)

    stored = db.store["company_users"][0]
    assert NEW_PASSWORD not in str(stored)
    assert stored["password_hash"].startswith("$argon2")


def test_reset_clears_a_lockout(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    """Otherwise a locked-out person resets and still cannot sign in."""
    from app.core.config import settings

    _user(users)
    for _ in range(settings.LOGIN_MAX_ATTEMPTS):
        with pytest.raises(InvalidCredentialsError):
            users.authenticate_company_user(
                email="person@acme.example", password="wrong-but-long-enough"
            )
    assert db.store["company_users"][0]["locked_until"] is not None

    token = _token_from(service.request_reset(email="person@acme.example"))
    service.complete_reset(presented=token, new_password=NEW_PASSWORD)

    assert db.store["company_users"][0]["locked_until"] is None
    assert users.authenticate_company_user(
        email="person@acme.example", password=NEW_PASSWORD
    )


def test_reset_moves_the_session_cutoff_forward(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    """This is what stands in for deleting sessions, which are signed tokens."""
    _user(users)
    assert db.store["company_users"][0]["sessions_valid_from"] is None

    token = _token_from(service.request_reset(email="person@acme.example"))
    service.complete_reset(presented=token, new_password=NEW_PASSWORD)

    assert db.store["company_users"][0]["sessions_valid_from"] is not None


def test_a_session_issued_before_the_reset_is_refused() -> None:
    """The cutoff must actually reject an older session token."""
    from app.api.deps import _issued_before_cutoff

    issued = datetime.now(timezone.utc) - timedelta(minutes=5)
    cutoff = datetime.now(timezone.utc).isoformat()
    assert _issued_before_cutoff(issued, cutoff) is True

    # A session issued after the reset survives.
    later = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert _issued_before_cutoff(later, cutoff) is False

    # No cutoff set: nothing to enforce.
    assert _issued_before_cutoff(issued, None) is False

    # An unreadable cutoff refuses, rather than granting access by default.
    assert _issued_before_cutoff(issued, "not-a-timestamp") is True


def test_weak_password_is_refused_with_specifics(
    service: PasswordResetService, users: UserService
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))

    with pytest.raises(WeakPasswordError) as exc:
        service.complete_reset(presented=token, new_password="alllowercase")

    message = str(exc.value).lower()
    assert "uppercase" in message and "number" in message and "symbol" in message


def test_a_refused_weak_password_does_not_spend_the_token(
    service: PasswordResetService, users: UserService
) -> None:
    """Otherwise one typo costs the person their link."""
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))

    with pytest.raises(WeakPasswordError):
        service.complete_reset(presented=token, new_password="tooweak")

    # Still usable.
    service.complete_reset(presented=token, new_password=NEW_PASSWORD)
    assert users.authenticate_company_user(
        email="person@acme.example", password=NEW_PASSWORD
    )


# =============================================================================
# Platform admins use the same flow
# =============================================================================


def test_admin_can_reset_through_the_same_flow(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _admin(users)
    pending = service.request_reset(email="ops@docflow.example")

    assert pending.kind == "platform_admin"
    token = _token_from(pending)
    assert service.check_token(token) == "platform_admin"

    service.complete_reset(presented=token, new_password=NEW_PASSWORD)
    assert users.authenticate_platform_admin(
        email="ops@docflow.example", password=NEW_PASSWORD
    )
    assert db.store["platform_admins"][0]["sessions_valid_from"] is not None


def test_the_token_records_exactly_one_subject(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    """prt_exactly_one_subject: never both, never neither."""
    _user(users)
    _admin(users)
    service.request_reset(email="person@acme.example")
    service.request_reset(email="ops@docflow.example")

    for row in db.store["password_reset_tokens"]:
        set_columns = [
            c for c in ("company_user_id", "platform_admin_id") if row.get(c)
        ]
        assert len(set_columns) == 1


# =============================================================================
# Audit
# =============================================================================


def test_request_and_completion_are_both_audited(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    token = _token_from(service.request_reset(email="person@acme.example"))
    service.complete_reset(presented=token, new_password=NEW_PASSWORD)

    actions = [e["action"] for e in db.store["audit_log"]]
    assert "password_reset.requested" in actions
    assert "password_reset.completed" in actions


def test_audit_never_records_the_token_or_password(
    service: PasswordResetService, users: UserService, db: StubClient
) -> None:
    _user(users)
    pending = service.request_reset(email="person@acme.example")
    token = _token_from(pending)
    service.complete_reset(presented=token, new_password=NEW_PASSWORD)

    serialized = str(db.store["audit_log"])
    assert token not in serialized
    assert NEW_PASSWORD not in serialized
    assert "person@acme.example" not in serialized
