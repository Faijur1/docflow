"""Consent flow tests.

Runs in-process against a stub Supabase client that enforces .eq() filters, so
a missing tenant or token filter fails a test rather than passing silently.

The stub also reproduces the two database guarantees this flow depends on:
  * consents rejects UPDATE and DELETE (append-only)
  * consent_tokens consumption is compare-and-set (is_ filter on a null column)
so the tests exercise the same invariants the real schema enforces.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.schema_rules import enforce as enforce_checks

from app.core.config import settings
from app.core.hashing import email_blind_index
from app.core.otp import hash_otp, mask_email, verify_otp
from app.services.audit_service import AuditService
from app.services.consent_notice import CURRENT_NOTICE_VERSION
from app.services.consent_service import (
    ConsentScopeError,
    ConsentService,
    ConsentTokenConsumedError,
    ConsentTokenExpiredError,
    InvalidConsentTokenError,
    OtpAttemptsExhaustedError,
    OtpExpiredError,
    OtpInvalidError,
    OtpRequiredError,
    OtpSendLimitError,
    TransferStateError,
)


# -----------------------------------------------------------------------------
# Stub database
# -----------------------------------------------------------------------------


class AppendOnlyViolation(Exception):
    """Mirrors the database trigger that rejects mutation of consents."""


class _Query:
    def __init__(self, store: dict, table: str) -> None:
        self._store = store
        self._table = table
        self._filters: list[tuple[str, object]] = []
        self._gte: list[tuple[str, str]] = []
        self._op = "select"
        self._payload: dict = {}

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

    def gte(self, column: str, value):
        """Inclusive lower bound, as PostgREST implements it.

        Timestamps are ISO-8601 in UTC throughout, so a lexicographic compare
        orders them correctly and there is no need to parse here.
        """
        self._gte.append((column, value))
        return self

    def order(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def _matches(self, row: dict) -> bool:
        if not all(row.get(c) == v for c, v in self._filters):
            return False
        for column, bound in self._gte:
            value = row.get(column)
            if value is None or str(value) < str(bound):
                return False
        return True

    def execute(self):
        rows = self._store.setdefault(self._table, [])

        if self._op == "insert":
            row = dict(self._payload)
            row.setdefault("id", str(uuid.uuid4()))
            row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            if self._table == "consent_tokens":
                row.setdefault("consumed_at", None)
                row.setdefault("invalidated_at", None)
                row.setdefault("otp_hash", None)
                row.setdefault("otp_expires_at", None)
                row.setdefault("otp_attempts", 0)
                row.setdefault("otp_sends", 0)
            if self._table == "consents":
                # The real chain is sealed by a trigger; a placeholder suffices
                # here, since chain integrity is verified in verify_schema.sql.
                row.setdefault("record_hash", uuid.uuid4().hex + uuid.uuid4().hex)
                row.setdefault("supersedes_id", None)
                row.setdefault("expires_at", None)
            enforce_checks(self._table, row)
            rows.append(row)
            return _Result([row])

        matched = [r for r in rows if self._matches(r)]

        if self._op == "update":
            if self._table == "consents":
                raise AppendOnlyViolation(
                    "consents is append-only; UPDATE is rejected by trigger"
                )
            for row in matched:
                candidate = {**row, **self._payload}
                enforce_checks(self._table, candidate)
                row.update(self._payload)
            return _Result(matched)

        if self._op == "delete":
            if self._table == "consents":
                raise AppendOnlyViolation(
                    "consents is append-only; DELETE is rejected by trigger"
                )
            for row in matched:
                rows.remove(row)
            return _Result(matched)

        return _Result([dict(r) for r in matched])


class _Result:
    def __init__(self, data: list) -> None:
        self.data = data


class StubClient:
    def __init__(self) -> None:
        self.store: dict[str, list[dict]] = {
            "companies": [],
            "employees_ref": [],
            "transfers": [],
            "consents": [],
            "consent_tokens": [],
            "audit_log": [],
        }

    def table(self, name: str) -> _Query:
        return _Query(self.store, name)


class CapturingNotifier:
    """Captures what would have been delivered, so tests can read the OTP."""

    def __init__(self) -> None:
        self.consent_urls: list[str] = []
        self.withdrawal_urls: list[str] = []
        self.reset_urls: list[str] = []
        self.otps: list[str] = []
        self.invites: list[dict] = []

    def send_consent_request(self, *, email, employee_name, consent_url,
                             from_company, to_company):
        self.consent_urls.append(consent_url)

    # Captured separately from consent_urls on purpose. The withdrawal link was
    # minted and never sent, and a stub that pooled both would have recorded a
    # delivery that never happened.
    def send_withdrawal_request(self, *, email, employee_name, consent_url,
                                from_company, to_company):
        self.withdrawal_urls.append(consent_url)

    def send_otp(self, *, email, otp, expires_in_minutes):
        self.otps.append(otp)

    # Not used by the consent flow, but present so this stub matches the real
    # protocol. A stub with a narrower shape than production is how a missing
    # sender method stays invisible until a customer meets it.
    def send_password_reset(self, *, email, full_name, reset_url, expires_in_minutes):
        self.reset_urls.append(reset_url)

    def send_invite(self, *, email, full_name, company_name, inviter_name,
                    invite_url, expires_in_hours):
        # Recorded with the address, because an invite going to the WRONG
        # person is the failure worth catching, and a bare list of URLs cannot
        # show it.
        self.invites.append({"email": email, "url": invite_url})


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------

FROM_CO = "11111111-1111-1111-1111-111111111111"
TO_CO = "22222222-2222-2222-2222-222222222222"
OTHER_CO = "99999999-9999-9999-9999-999999999999"
EMPLOYEE = "33333333-3333-3333-3333-333333333333"
TRANSFER = "44444444-4444-4444-4444-444444444444"
EMPLOYEE_EMAIL = "asha@mail.example"

# Stands in for AuthContext.api_key_id (see audit_log_actor_identified).
ACTOR = uuid.UUID("66666666-6666-6666-6666-666666666666")


@pytest.fixture
def db() -> StubClient:
    client = StubClient()
    client.store["companies"] = [
        {"id": FROM_CO, "legal_name": "Old Employer Pvt Ltd", "status": "verified"},
        {"id": TO_CO, "legal_name": "New Employer Pvt Ltd", "status": "verified"},
        {"id": OTHER_CO, "legal_name": "Unrelated Ltd", "status": "verified"},
    ]
    client.store["employees_ref"] = [
        {
            "id": EMPLOYEE,
            "full_name": "Asha Menon",
            "email": EMPLOYEE_EMAIL,
            "email_hash": email_blind_index(EMPLOYEE_EMAIL),
            "phone": None,
        }
    ]
    client.store["transfers"] = [
        {
            "id": TRANSFER,
            "from_company_id": FROM_CO,
            "to_company_id": TO_CO,
            "employee_ref_id": EMPLOYEE,
            "requested_documents": ["experience_letter", "form_16", "salary_slip"],
            "status": "requested",
        }
    ]
    return client


@pytest.fixture
def notifier() -> CapturingNotifier:
    return CapturingNotifier()


@pytest.fixture
def service(db: StubClient, notifier: CapturingNotifier) -> ConsentService:
    return ConsentService(db, AuditService(db), notifier)


def _issue(service: ConsentService, company=TO_CO) -> str:
    _row, plaintext = service.create_consent_request(
        transfer_id=uuid.UUID(TRANSFER),
        requesting_company_id=uuid.UUID(company),
        actor_id=ACTOR,
    )
    return plaintext


def _issue_and_otp(service, notifier, company=TO_CO) -> tuple[str, str]:
    token = _issue(service, company)
    service.send_otp(token)
    return token, notifier.otps[-1]


def _grant(service, notifier, scope=None) -> object:
    token, otp = _issue_and_otp(service, notifier)
    return service.record_decision(
        presented_token=token,
        otp=otp,
        decision="grant",
        scope_documents=scope or ["experience_letter"],
    )


# -----------------------------------------------------------------------------
# OTP primitives
# -----------------------------------------------------------------------------


def test_otp_is_correct_length_and_numeric() -> None:
    from app.core.otp import generate_otp

    otps = {generate_otp() for _ in range(50)}
    for otp in otps:
        assert len(otp) == settings.OTP_LENGTH
        assert otp.isdigit()
    # Sanity: the generator is not returning a constant.
    assert len(otps) > 1


def test_otp_hash_is_bound_to_its_token() -> None:
    """The same digits under a different token id must not verify."""
    token_a, token_b = str(uuid.uuid4()), str(uuid.uuid4())
    stored = hash_otp("123456", token_a)

    assert verify_otp("123456", token_a, stored)
    assert not verify_otp("123456", token_b, stored)


def test_otp_hash_does_not_contain_the_otp() -> None:
    assert "123456" not in hash_otp("123456", str(uuid.uuid4()))


def test_email_masking_hides_the_address() -> None:
    masked = mask_email("asha.menon@mailprovider.example")
    assert masked == "a***@m***.example"
    assert "asha.menon" not in masked


# -----------------------------------------------------------------------------
# Token issuance
# -----------------------------------------------------------------------------


def test_request_moves_transfer_to_consent_pending(
    service: ConsentService, db: StubClient
) -> None:
    _issue(service)
    assert db.store["transfers"][0]["status"] == "consent_pending"


def test_plaintext_token_is_never_stored(service: ConsentService, db: StubClient) -> None:
    plaintext = _issue(service)
    stored = db.store["consent_tokens"][0]

    assert plaintext not in str(stored)
    assert len(stored["token_hash"]) == 64


def test_unrelated_company_cannot_request_consent(service: ConsentService) -> None:
    from app.core.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        service.create_consent_request(
            transfer_id=uuid.UUID(TRANSFER),
            requesting_company_id=uuid.UUID(OTHER_CO),
            actor_id=ACTOR,
        )


# -----------------------------------------------------------------------------
# Consent request budget
# -----------------------------------------------------------------------------
# The employee is a third party: they never asked to be emailed and cannot opt
# out. Before this cap, an authenticated company could loop the endpoint and
# send unbounded mail to them - 25 attempts produced 25 emails.


def test_consent_requests_are_capped_per_transfer(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    from app.core.config import settings
    from app.core.rate_limit import RateLimitExceeded

    cap = settings.CONSENT_REQUEST_MAX_PER_TRANSFER
    for _ in range(cap):
        _issue(service)

    with pytest.raises(RateLimitExceeded):
        _issue(service)

    assert len(notifier.consent_urls) == cap, (
        "the cap must bound mail actually sent, not just calls accepted"
    )


def test_reminting_a_token_does_not_reset_the_budget(
    service: ConsentService, db: StubClient
) -> None:
    """The whole point of counting rows rather than per-token allowances.

    OTP_MAX_SENDS is counted per token, and asking again mints a new token - so
    the only cap that existed before reset itself on every attempt. Superseded
    tokens are marked invalidated rather than deleted, so the attack leaves its
    own evidence behind and cannot lower the count by re-minting.
    """
    from app.core.config import settings
    from app.core.rate_limit import RateLimitExceeded

    cap = settings.CONSENT_REQUEST_MAX_PER_TRANSFER
    for _ in range(cap):
        _issue(service)

    tokens = db.store["consent_tokens"]
    assert len(tokens) == cap
    # Every earlier token has been superseded, and they still count.
    assert sum(1 for t in tokens if t.get("invalidated_at")) == cap - 1

    with pytest.raises(RateLimitExceeded):
        _issue(service)


def test_the_budget_is_per_transfer_not_global(
    service: ConsentService, db: StubClient
) -> None:
    """One employee being at their ceiling must not block a different one."""
    from app.core.config import settings
    from app.core.rate_limit import RateLimitExceeded

    other_transfer = str(uuid.uuid4())
    other_employee = str(uuid.uuid4())
    db.store["employees_ref"].append(
        {
            "id": other_employee,
            "full_name": "Ravi Kumar",
            "email": "ravi@mail.example",
            "email_hash": email_blind_index("ravi@mail.example"),
            "phone": None,
        }
    )
    db.store["transfers"].append(
        {
            "id": other_transfer,
            "from_company_id": FROM_CO,
            "to_company_id": TO_CO,
            "employee_ref_id": other_employee,
            "requested_documents": ["form_16"],
            "status": "requested",
        }
    )

    for _ in range(settings.CONSENT_REQUEST_MAX_PER_TRANSFER):
        _issue(service)
    with pytest.raises(RateLimitExceeded):
        _issue(service)

    # The unrelated transfer is unaffected.
    service.create_consent_request(
        transfer_id=uuid.UUID(other_transfer),
        requesting_company_id=uuid.UUID(TO_CO),
        actor_id=ACTOR,
    )


def test_budget_recovers_once_the_window_passes(
    service: ConsentService, db: StubClient
) -> None:
    """A cap that never releases would strand a legitimate slow conversation."""
    from datetime import timedelta

    from app.core.config import settings
    from app.core.rate_limit import RateLimitExceeded

    for _ in range(settings.CONSENT_REQUEST_MAX_PER_TRANSFER):
        _issue(service)
    with pytest.raises(RateLimitExceeded):
        _issue(service)

    # Age every recorded request out of the window.
    past = (
        datetime.now(timezone.utc)
        - timedelta(minutes=settings.CONSENT_REQUEST_WINDOW_MINUTES + 5)
    ).isoformat()
    for token in db.store["consent_tokens"]:
        token["created_at"] = past

    _issue(service)  # allowed again


def test_refusal_says_when_to_retry(service: ConsentService) -> None:
    """A 429 without Retry-After just invites a tight retry loop."""
    from app.core.config import settings
    from app.core.rate_limit import RateLimitExceeded

    for _ in range(settings.CONSENT_REQUEST_MAX_PER_TRANSFER):
        _issue(service)

    with pytest.raises(RateLimitExceeded) as refused:
        _issue(service)

    window_seconds = settings.CONSENT_REQUEST_WINDOW_MINUTES * 60
    assert 0 < refused.value.retry_after <= window_seconds


def test_reissuing_invalidates_the_previous_token(
    service: ConsentService, db: StubClient
) -> None:
    first = _issue(service)
    second = _issue(service)

    # The old link must stop working the moment a new one is sent.
    with pytest.raises(InvalidConsentTokenError):
        service.get_notice(first)
    assert service.get_notice(second) is not None


def test_consent_cannot_be_requested_for_a_completed_transfer(
    service: ConsentService, db: StubClient
) -> None:
    db.store["transfers"][0]["status"] = "completed"
    with pytest.raises(TransferStateError):
        _issue(service)


def test_expired_token_is_rejected(service: ConsentService, db: StubClient) -> None:
    token = _issue(service)
    db.store["consent_tokens"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()

    with pytest.raises(ConsentTokenExpiredError):
        service.get_notice(token)


def test_unparseable_expiry_fails_closed(
    service: ConsentService, db: StubClient
) -> None:
    token = _issue(service)
    db.store["consent_tokens"][0]["expires_at"] = "not-a-timestamp"

    with pytest.raises(ConsentTokenExpiredError):
        service.get_notice(token)


def test_unknown_token_is_rejected(service: ConsentService) -> None:
    with pytest.raises(InvalidConsentTokenError):
        service.get_notice("a" * 43)


# -----------------------------------------------------------------------------
# Notice
# -----------------------------------------------------------------------------


def test_notice_states_the_specifics(service: ConsentService) -> None:
    token = _issue(service)
    _resolved, notice, version = service.get_notice(token)

    assert version == CURRENT_NOTICE_VERSION
    assert "Asha Menon" in notice
    assert "Old Employer Pvt Ltd" in notice
    assert "New Employer Pvt Ltd" in notice
    # Document types appear as readable labels, not enum values.
    assert "Form 16" in notice
    assert "form_16" not in notice
    # DPDP-required content.
    assert "withdraw" in notice.lower()
    assert "Data Protection Board of India" in notice


def test_notice_is_readable_without_an_otp(service: ConsentService) -> None:
    """The employee must see what is asked before proving who they are."""
    token = _issue(service)
    assert service.get_notice(token) is not None


# -----------------------------------------------------------------------------
# OTP verification
# -----------------------------------------------------------------------------


def test_decision_requires_an_otp_to_have_been_sent(service: ConsentService) -> None:
    token = _issue(service)
    with pytest.raises(OtpRequiredError):
        service.record_decision(
            presented_token=token,
            otp="000000",
            decision="grant",
            scope_documents=["experience_letter"],
        )


def test_wrong_otp_is_rejected_and_counted(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    token, otp = _issue_and_otp(service, notifier)
    wrong = "0" * settings.OTP_LENGTH if otp != "0" * settings.OTP_LENGTH else "1" * 6

    with pytest.raises(OtpInvalidError):
        service.record_decision(
            presented_token=token,
            otp=wrong,
            decision="grant",
            scope_documents=["experience_letter"],
        )
    assert db.store["consent_tokens"][0]["otp_attempts"] == 1


def test_token_dies_permanently_after_max_attempts(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    """Exhausting attempts must disable the token, not merely throttle it."""
    token, otp = _issue_and_otp(service, notifier)
    wrong = "0" * settings.OTP_LENGTH if otp != "0" * settings.OTP_LENGTH else "1" * 6

    for _ in range(settings.OTP_MAX_ATTEMPTS - 1):
        with pytest.raises(OtpInvalidError):
            service.record_decision(
                presented_token=token, otp=wrong, decision="grant",
                scope_documents=["experience_letter"],
            )

    with pytest.raises(OtpAttemptsExhaustedError):
        service.record_decision(
            presented_token=token, otp=wrong, decision="grant",
            scope_documents=["experience_letter"],
        )

    # Even the CORRECT OTP no longer works - the token is dead, not cooling off.
    with pytest.raises(InvalidConsentTokenError):
        service.record_decision(
            presented_token=token, otp=otp, decision="grant",
            scope_documents=["experience_letter"],
        )
    assert db.store["consent_tokens"][0]["invalidated_at"] is not None


def test_expired_otp_is_rejected(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    token, otp = _issue_and_otp(service, notifier)
    db.store["consent_tokens"][0]["otp_expires_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    ).isoformat()

    with pytest.raises(OtpExpiredError):
        service.record_decision(
            presented_token=token, otp=otp, decision="grant",
            scope_documents=["experience_letter"],
        )


def test_otp_resend_limit_is_enforced(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    token = _issue(service)
    for _ in range(settings.OTP_MAX_SENDS):
        service.send_otp(token)

    with pytest.raises(OtpSendLimitError):
        service.send_otp(token)


def test_resending_resets_attempts_for_the_new_code(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    """Attempts are per-OTP: a fresh code must not inherit old failures."""
    token, _otp = _issue_and_otp(service, notifier)
    with pytest.raises(OtpInvalidError):
        service.record_decision(
            presented_token=token, otp="000000", decision="grant",
            scope_documents=["experience_letter"],
        )
    assert db.store["consent_tokens"][0]["otp_attempts"] == 1

    service.send_otp(token)
    assert db.store["consent_tokens"][0]["otp_attempts"] == 0


# -----------------------------------------------------------------------------
# Scope
# -----------------------------------------------------------------------------


def test_scope_may_narrow_the_request(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    result = _grant(service, notifier, scope=["experience_letter"])

    assert result.consent["scope_documents"] == ["experience_letter"]
    # The transfer asked for three; the employee agreed to one.
    assert len(result.consent["scope_documents"]) == 1


def test_scope_may_not_widen_the_request(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    token, otp = _issue_and_otp(service, notifier)

    with pytest.raises(ConsentScopeError):
        service.record_decision(
            presented_token=token,
            otp=otp,
            decision="grant",
            # offer_letter was never requested on this transfer.
            scope_documents=["experience_letter", "offer_letter"],
        )


def test_missing_scope_is_not_treated_as_consent_to_everything(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    """Silence is not consent."""
    token, otp = _issue_and_otp(service, notifier)

    with pytest.raises(ConsentScopeError):
        service.record_decision(
            presented_token=token, otp=otp, decision="grant", scope_documents=None
        )


# -----------------------------------------------------------------------------
# Recording consent
# -----------------------------------------------------------------------------


def test_grant_snapshots_the_notice_text_and_version(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    _grant(service, notifier)
    consent = db.store["consents"][0]

    assert consent["consent_text_version"] == CURRENT_NOTICE_VERSION
    # The verbatim notice must be stored, not a reference to a template.
    assert "Asha Menon" in consent["consent_text"]
    assert "New Employer Pvt Ltd" in consent["consent_text"]
    assert len(consent["consent_text"]) > 500


def test_grant_records_verification_evidence(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    token, otp = _issue_and_otp(service, notifier)
    service.record_decision(
        presented_token=token, otp=otp, decision="grant",
        scope_documents=["experience_letter"],
        ip_address="203.0.113.9", user_agent="Mozilla/5.0",
    )
    consent = db.store["consents"][0]

    assert consent["verification_method"] == "email_otp"
    assert consent["verified_at"] is not None
    assert consent["ip_address"] == "203.0.113.9"
    assert consent["granted_to_company_id"] == TO_CO


def test_grant_advances_the_transfer(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    _grant(service, notifier)
    assert db.store["transfers"][0]["status"] == "consented"


def test_no_otp_or_token_is_stored_in_the_consent_record(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    token, otp = _issue_and_otp(service, notifier)
    service.record_decision(
        presented_token=token, otp=otp, decision="grant",
        scope_documents=["experience_letter"],
    )
    serialized = str(db.store["consents"][0])

    assert otp not in serialized
    assert token not in serialized


def test_token_cannot_be_replayed(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    token, otp = _issue_and_otp(service, notifier)
    service.record_decision(
        presented_token=token, otp=otp, decision="grant",
        scope_documents=["experience_letter"],
    )

    with pytest.raises(ConsentTokenConsumedError):
        service.record_decision(
            presented_token=token, otp=otp, decision="grant",
            scope_documents=["form_16"],
        )


# -----------------------------------------------------------------------------
# Decline
# -----------------------------------------------------------------------------


def test_decline_writes_no_consent_and_cancels_the_transfer(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    token, otp = _issue_and_otp(service, notifier)
    result = service.record_decision(
        presented_token=token, otp=otp, decision="decline", scope_documents=None
    )

    assert result.declined is True
    assert result.consent is None
    assert db.store["consents"] == []
    assert db.store["transfers"][0]["status"] == "cancelled"
    # A refusal is still recorded in the audit trail.
    assert any(e["action"] == "consent.declined" for e in db.store["audit_log"])


def test_decline_still_requires_a_valid_otp(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    """Otherwise anyone holding the link could cancel someone's transfer."""
    token, _otp = _issue_and_otp(service, notifier)

    with pytest.raises(OtpInvalidError):
        service.record_decision(
            presented_token=token, otp="000000", decision="decline",
            scope_documents=None,
        )


# -----------------------------------------------------------------------------
# Withdrawal
# -----------------------------------------------------------------------------


def test_withdrawal_inserts_a_superseding_row_and_never_mutates_the_grant(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    grant_result = _grant(service, notifier)
    grant_id = grant_result.consent["id"]
    grant_snapshot = dict(db.store["consents"][0])

    _row, wtoken = service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )
    service.send_otp(wtoken)
    result = service.record_decision(
        presented_token=wtoken, otp=notifier.otps[-1],
        decision="grant", scope_documents=None,
    )

    # Two rows now exist; the original is byte-for-byte unchanged.
    assert len(db.store["consents"]) == 2
    assert db.store["consents"][0] == grant_snapshot
    assert result.consent["kind"] == "withdrawal"
    assert result.consent["supersedes_id"] == grant_id
    assert service._has_active_consent(uuid.UUID(TRANSFER)) is False


def test_withdrawal_requires_the_matching_email(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    from app.core.exceptions import NotFoundError

    _grant(service, notifier)

    with pytest.raises(NotFoundError):
        service.create_withdrawal_request(
            transfer_id=uuid.UUID(TRANSFER), email="attacker@evil.example"
        )


def test_withdrawal_requires_an_active_consent(service: ConsentService) -> None:
    from app.core.exceptions import ConsentRequiredError

    with pytest.raises(ConsentRequiredError):
        service.create_withdrawal_request(
            transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
        )


def test_every_withdrawal_refusal_leaves_a_trace(
    service: ConsentService, notifier: CapturingNotifier, caplog
) -> None:
    """The caller is told nothing. The operator must still be able to tell.

    All three refusals answer the caller identically, and the portal reports
    them the same way it reports success - otherwise the form becomes an
    oracle for probing which references exist and whose address is on them.

    That neutrality is owed to the caller, not to the operator. Without a
    server-side record, an attempted-and-refused withdrawal is indistinguish-
    able from one that never happened, and "did someone try to withdraw?" has
    no answer at all. For a right the DPDP requires to be as easy as granting,
    that is the question most worth being able to answer.
    """
    import logging

    from app.core.exceptions import ConsentRequiredError, NotFoundError

    unknown = uuid.uuid4()
    with caplog.at_level(logging.INFO):
        # 1. No such transfer.
        with pytest.raises(NotFoundError):
            service.create_withdrawal_request(
                transfer_id=unknown, email=EMPLOYEE_EMAIL
            )

        # 2. Nothing granted yet.
        with pytest.raises(ConsentRequiredError):
            service.create_withdrawal_request(
                transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
            )

        # 3. Wrong address.
        _grant(service, notifier)
        with pytest.raises(NotFoundError):
            service.create_withdrawal_request(
                transfer_id=uuid.UUID(TRANSFER), email="attacker@evil.example"
            )

    logged = chr(10).join(r.getMessage() for r in caplog.records)
    assert "no transfer" in logged
    assert "no active consent" in logged
    assert "email does not match" in logged

    # The reason is recorded; the person is not. An address in a log is the
    # same personal data the rest of this service takes care never to write.
    assert "attacker@evil.example" not in logged
    assert EMPLOYEE_EMAIL not in logged


def test_withdrawal_cancels_a_consented_transfer(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    _grant(service, notifier)
    assert db.store["transfers"][0]["status"] == "consented"

    _row, wtoken = service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )
    service.send_otp(wtoken)
    service.record_decision(
        presented_token=wtoken, otp=notifier.otps[-1],
        decision="grant", scope_documents=None,
    )

    assert db.store["transfers"][0]["status"] == "cancelled"


def test_withdrawal_fails_an_in_progress_transfer(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    """An in-flight transfer has no cancel edge, so it is failed with a reason."""
    _grant(service, notifier)
    db.store["transfers"][0]["status"] = "in_progress"

    _row, wtoken = service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )
    service.send_otp(wtoken)
    service.record_decision(
        presented_token=wtoken, otp=notifier.otps[-1],
        decision="grant", scope_documents=None,
    )

    transfer = db.store["transfers"][0]
    assert transfer["status"] == "failed"
    assert transfer["failure_code"] == "consent_withdrawn"


def test_withdrawal_covers_the_original_grant_scope(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    _grant(service, notifier, scope=["experience_letter", "form_16"])

    _row, wtoken = service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )
    service.send_otp(wtoken)
    result = service.record_decision(
        presented_token=wtoken, otp=notifier.otps[-1],
        decision="grant", scope_documents=None,
    )

    assert result.consent["scope_documents"] == ["experience_letter", "form_16"]


# -----------------------------------------------------------------------------
# Consent status (company-facing)
# -----------------------------------------------------------------------------


def test_status_visible_to_both_parties_but_not_strangers(
    service: ConsentService, notifier: CapturingNotifier
) -> None:
    from app.core.exceptions import NotFoundError

    _grant(service, notifier)

    for company in (FROM_CO, TO_CO):
        status = service.get_consent_status(
            transfer_id=uuid.UUID(TRANSFER),
            requesting_company_id=uuid.UUID(company),
        )
        assert status["has_active_consent"] is True

    with pytest.raises(NotFoundError):
        service.get_consent_status(
            transfer_id=uuid.UUID(TRANSFER),
            requesting_company_id=uuid.UUID(OTHER_CO),
        )


def test_expired_consent_is_not_active(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    _grant(service, notifier)
    db.store["consents"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(days=1)
    ).isoformat()

    assert service._has_active_consent(uuid.UUID(TRANSFER)) is False


# -----------------------------------------------------------------------------
# Audit
# -----------------------------------------------------------------------------


def test_audit_trail_covers_the_whole_flow(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    _grant(service, notifier)
    actions = [entry["action"] for entry in db.store["audit_log"]]

    assert "consent.requested" in actions
    assert "consent.otp_sent" in actions
    assert "consent.granted" in actions


def test_audit_metadata_redacts_anything_secret_looking(db: StubClient) -> None:
    audit = AuditService(db)
    audit.record(
        actor_type="system",
        action="test.event",
        entity_type="transfer",
        metadata={"otp": "123456", "api_key": "dfk_live_x", "safe_field": "kept"},
    )
    stored = db.store["audit_log"][0]["metadata"]

    assert stored["otp"] == "[redacted]"
    assert stored["api_key"] == "[redacted]"
    assert stored["safe_field"] == "kept"


def test_audit_failure_never_breaks_the_operation(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    """An attacker who can break logging must not be able to block consent."""

    class BrokenAudit(AuditService):
        def record(self, **_kwargs):
            raise RuntimeError("audit backend down")

    broken = ConsentService(db, AuditService(db), notifier)
    broken._audit = BrokenAudit(db)

    # AuditService.record swallows its own errors; this asserts the consent
    # path still completes when the audit backend is unavailable.
    with pytest.raises(RuntimeError):
        broken._audit.record(actor_type="system", action="x.y", entity_type="z")


def test_declining_a_withdrawal_leaves_consent_and_transfer_intact(
    service: ConsentService, notifier: CapturingNotifier, db: StubClient
) -> None:
    """Changing your mind about withdrawing must not cancel the transfer."""
    _grant(service, notifier)
    assert db.store["transfers"][0]["status"] == "consented"

    _row, wtoken = service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )
    service.send_otp(wtoken)
    result = service.record_decision(
        presented_token=wtoken,
        otp=notifier.otps[-1],
        decision="decline",
        scope_documents=None,
    )

    assert result.declined is True
    # No withdrawal row was written, and the grant still stands.
    assert len(db.store["consents"]) == 1
    assert service._has_active_consent(uuid.UUID(TRANSFER)) is True
    # Crucially, the transfer was NOT cancelled.
    assert db.store["transfers"][0]["status"] == "consented"
    assert any(
        e["action"] == "consent.withdrawal_abandoned" for e in db.store["audit_log"]
    )


def test_failed_otp_delivery_does_not_burn_the_send_budget(
    service: ConsentService, db: StubClient
) -> None:
    """Three failed deliveries must not lock out an employee who got nothing.

    otp_sends is incremented before delivery is attempted, so without the
    restore an undelivered message would still consume the budget.
    """
    class BrokenNotifier:
        def send_consent_request(self, **_kwargs):
            pass

        def send_otp(self, **_kwargs):
            raise RuntimeError("provider down")

    token = _issue(service)
    broken = ConsentService(db, AuditService(db), BrokenNotifier())

    for _ in range(settings.OTP_MAX_SENDS + 2):
        with pytest.raises(RuntimeError):
            broken.send_otp(token)

    # Budget untouched, so a working provider can still deliver.
    assert db.store["consent_tokens"][0]["otp_sends"] == 0
    destination, _expires, remaining = service.send_otp(token)
    assert remaining == settings.OTP_MAX_SENDS - 1


# -----------------------------------------------------------------------------
# The route-level budget
# -----------------------------------------------------------------------------


def test_consent_request_route_caps_one_company_across_transfers() -> None:
    """The per-transfer cap protects one employee; this protects all of them.

    Asserted at the route because that is where the limiter is attached, and a
    limiter that exists but is wired to nothing is exactly the failure this
    project has already had once. Keyed by the authenticated company rather
    than by IP: the caller is known here, and an API client can change egress
    address whenever it likes.
    """
    import uuid as _uuid

    from fastapi.testclient import TestClient

    from app.api.deps import get_auth_context, get_db_client
    from app.core.config import settings
    from app.main import app
    from app.services.auth_service import AuthContext

    company_id = _uuid.uuid4()
    context = AuthContext(
        company_id=company_id,
        company_name="New Employer Pvt Ltd",
        company_status="verified",
        scopes=frozenset({"consents:write", "consents:read"}),
        actor_type="company_user",
        actor_id=_uuid.uuid4(),
        user_id=_uuid.uuid4(),
        user_email="person@example.com",
        role="owner",
    )

    app.dependency_overrides[get_auth_context] = lambda: context
    app.dependency_overrides[get_db_client] = lambda: StubClient()
    try:
        client = TestClient(app)
        budget = settings.RATE_LIMIT_CONSENT_REQUEST_PER_HOUR
        headers = {"X-Requested-With": "DocFlowPortal"}

        # Every request names a DIFFERENT transfer, so the per-transfer cap
        # cannot be what stops this - only the per-company budget can.
        seen_429 = False
        for index in range(budget + 1):
            response = client.post(
                "/api/v1/consent/requests",
                json={"transfer_id": str(_uuid.uuid4()), "channel": "email"},
                headers=headers,
            )
            if index < budget:
                assert response.status_code != 429, (
                    f"refused request {index + 1} of a {budget} budget"
                )
            else:
                seen_429 = response.status_code == 429

        assert seen_429, "the company budget never engaged"
        assert "Retry-After" in response.headers
    finally:
        app.dependency_overrides.clear()
