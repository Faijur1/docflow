"""Proving control of a company's own email domain.

The property that matters most is what accepting a code does NOT do.

`verified_domain` was previously written by nothing, and the column it replaced
was self-declared - a registrant on Gmail could assert any corporate domain and
have it stored as verified. A code sent to that domain fixes exactly that, and
nothing more: it shows somebody controls a mailbox. It does not show the company
exists, trades, or that this person may act for it.

So these tests pin that `status` is untouched. If accepting a code ever
approved the company, the human review this platform depends on would have been
replaced by an automated check of something else entirely.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import settings
from app.services.audit_service import AuditService
from app.services.domain_verification_service import (
    CodeAttemptsExhaustedError,
    CodeExpiredError,
    CodeInvalidError,
    DomainVerificationNotApplicableError,
    DomainVerificationService,
    NoLiveCodeError,
)
from tests.test_consent import CapturingNotifier
from tests.test_transfer import ACTOR, NEW_CO, StubClient, db  # noqa: F401

CORPORATE = "acme.example"


@pytest.fixture
def notifier() -> CapturingNotifier:
    return CapturingNotifier()


@pytest.fixture
def service(db: StubClient, notifier: CapturingNotifier) -> DomainVerificationService:
    return DomainVerificationService(db, AuditService(db), notifier)


def company(db: StubClient) -> dict:
    """The company under test, found by id.

    Not companies[0]: the shared fixture seeds several, and indexing by
    position asserted against whichever happened to be first - which is how
    four of these tests read a different company's verified_domain.
    """
    return next(c for c in db.store["companies"] if c["id"] == NEW_CO)


def seed_company(
    db: StubClient,
    *,
    path: str = "domain",
    claimed: str | None = CORPORATE,
    verified: str | None = None,
    status: str = "pending_verification",
) -> None:
    # UPDATE the row the shared fixture already seeded, rather than appending a
    # second with the same id. A duplicate primary key is not a state the
    # database can be in, and limit(1) would return whichever came first.
    company(db).update(
        {
            "legal_name": "Acme Pvt Ltd",
            "status": status,
            "verification_path": path,
            "claimed_domain": claimed,
            "verified_domain": verified,
            "domain_verified_at": None,
        }
    )


def issue(service, address: str = f"hr@{CORPORATE}") -> dict:
    """As a signed-in company user, which is how registration leaves them.

    actor_type and actor_id are the ACTING identity, for the audit trail;
    company_user_id is whose mailbox gets marked verified. They are separate
    because an API key can drive this route and has no address to confirm -
    and because audit_log refuses any non-system actor without an id.
    """
    return service.issue(
        company_id=uuid.UUID(NEW_CO),
        actor_type="company_user",
        actor_id=ACTOR,
        company_user_id=ACTOR,
        sent_to=address,
    )


# -----------------------------------------------------------------------------
# The whole way through
# -----------------------------------------------------------------------------


def test_a_code_proves_the_domain_and_nothing_else(service, db, notifier) -> None:
    """The central property of this whole step."""
    seed_company(db)
    issue(service)

    result = service.confirm(
        company_id=uuid.UUID(NEW_CO),
        otp=notifier.otps[-1],
        actor_type="company_user",
        actor_id=ACTOR,
        company_user_id=ACTOR,
    )

    assert company(db)["verified_domain"] == CORPORATE
    assert company(db)["domain_verified_at"] is not None
    # Untouched. A mailbox is not a company.
    assert company(db)["status"] == "pending_verification"
    assert result["company_status"] == "pending_verification"


def test_the_response_reports_the_company_as_still_pending(service, db, notifier) -> None:
    """Said explicitly, so an interface cannot tell the user they are done."""
    seed_company(db)
    issue(service)

    result = service.confirm(company_id=uuid.UUID(NEW_CO), otp=notifier.otps[-1],
                    actor_type="company_user", actor_id=ACTOR)

    assert result["domain_verified"] is True
    assert result["company_status"] != "verified"


def test_the_registrants_address_is_marked_verified(service, db, notifier) -> None:
    """The code arrived there, which is the only honest basis for the column."""
    seed_company(db)
    db.store.setdefault("company_users", []).append(
        {"id": str(ACTOR), "company_id": NEW_CO, "email": f"hr@{CORPORATE}",
         "full_name": "HR", "password_hash": "$argon2id$x", "role": "owner",
         "email_verified_at": None}
    )
    issue(service)

    service.confirm(company_id=uuid.UUID(NEW_CO), otp=notifier.otps[-1],
                    actor_type="company_user", actor_id=ACTOR, company_user_id=ACTOR)

    assert db.store["company_users"][0]["email_verified_at"] is not None


def test_what_was_proven_is_what_the_code_was_sent_to(service, db, notifier) -> None:
    """Not the company's current claim.

    If the claim changes after a code is issued, accepting that code attests to
    the domain it was actually sent to. Reading the claim at confirm time would
    let a company change it mid-flight and have the code vouch for the new one.
    """
    seed_company(db)
    issue(service)

    company(db)["claimed_domain"] = "somewhere-else.example"

    service.confirm(company_id=uuid.UUID(NEW_CO), otp=notifier.otps[-1],
                    actor_type="company_user", actor_id=ACTOR)

    assert company(db)["verified_domain"] == CORPORATE


# -----------------------------------------------------------------------------
# Where a code may be sent
# -----------------------------------------------------------------------------


def test_the_code_cannot_be_sent_off_the_claimed_domain(service, db) -> None:
    """Otherwise it proves control of a different mailbox, which is not the
    question being asked."""
    seed_company(db)

    with pytest.raises(DomainVerificationNotApplicableError):
        issue(service, "someone@gmail.com")


def test_a_role_address_on_the_domain_is_allowed(service, db, notifier) -> None:
    """So a registrant can use hr@ rather than their own name."""
    seed_company(db)

    issue(service, f"careers@{CORPORATE}")

    assert notifier.otps


def test_a_documents_path_company_cannot_verify_by_domain(service, db) -> None:
    """There is no domain to check, and telling them there is would be a lie
    they cannot act on."""
    seed_company(db, path="documents", claimed="gmail.com")

    with pytest.raises(DomainVerificationNotApplicableError):
        issue(service, "someone@gmail.com")


def test_the_documents_path_is_refused_even_with_a_corporate_claim(service, db) -> None:
    """The path check must stand on its own.

    The test above is satisfied by the free-provider guard alone - its claim is
    gmail.com - so removing the path check broke nothing. A company can be on
    the documents path with a perfectly good domain, because an admin may move
    it there to demand a registration number, and a mailbox code must not then
    short-circuit that decision. This is also what the
    companies_verified_domain_from_domain_path CHECK refuses in the database.
    """
    seed_company(db, path="documents", claimed=CORPORATE)

    with pytest.raises(DomainVerificationNotApplicableError):
        issue(service)


def test_an_already_verified_domain_is_not_re_verified(service, db) -> None:
    seed_company(db, verified=CORPORATE)
    company(db)["domain_verified_at"] = "2026-01-01T00:00:00+00:00"

    with pytest.raises(DomainVerificationNotApplicableError):
        issue(service)


# -----------------------------------------------------------------------------
# The code itself
# -----------------------------------------------------------------------------


def test_confirming_with_no_code_outstanding_is_refused(service, db) -> None:
    seed_company(db)

    with pytest.raises(NoLiveCodeError):
        service.confirm(company_id=uuid.UUID(NEW_CO), otp="123456",
                        actor_type="company_user", actor_id=ACTOR)


def test_a_wrong_code_is_counted(service, db, notifier) -> None:
    seed_company(db)
    issue(service)

    with pytest.raises(CodeInvalidError):
        service.confirm(company_id=uuid.UUID(NEW_CO), otp="000000",
                            actor_type="company_user", actor_id=ACTOR)

    assert db.store["company_domain_verifications"][0]["attempts"] == 1


def test_too_many_wrong_codes_kills_the_attempt(service, db, notifier) -> None:
    """Permanent, not a cooldown - which would only slow someone working
    through a six-digit space."""
    seed_company(db)
    issue(service)

    for _ in range(settings.OTP_MAX_ATTEMPTS):
        with pytest.raises((CodeInvalidError, CodeAttemptsExhaustedError)):
            service.confirm(company_id=uuid.UUID(NEW_CO), otp="000000",
                            actor_type="company_user", actor_id=ACTOR)

    assert db.store["company_domain_verifications"][0]["invalidated_at"] is not None
    assert company(db)["verified_domain"] is None


def test_an_expired_code_is_refused(service, db, notifier) -> None:
    seed_company(db)
    issue(service)
    db.store["company_domain_verifications"][0]["expires_at"] = "2020-01-01T00:00:00+00:00"

    with pytest.raises(CodeExpiredError):
        service.confirm(company_id=uuid.UUID(NEW_CO), otp=notifier.otps[-1],
                    actor_type="company_user", actor_id=ACTOR)

    assert company(db)["verified_domain"] is None


def test_an_unreadable_expiry_counts_as_expired(service, db, notifier) -> None:
    """A value we cannot interpret must not be treated as permission."""
    seed_company(db)
    issue(service)
    db.store["company_domain_verifications"][0]["expires_at"] = "not a timestamp"

    with pytest.raises(CodeExpiredError):
        service.confirm(company_id=uuid.UUID(NEW_CO), otp=notifier.otps[-1],
                    actor_type="company_user", actor_id=ACTOR)


def test_a_second_request_supersedes_the_first(service, db, notifier) -> None:
    """Two live codes mean the one the registrant is reading may not work."""
    seed_company(db)
    issue(service)
    first = notifier.otps[-1]

    issue(service)
    second = notifier.otps[-1]

    with pytest.raises(CodeInvalidError):
        service.confirm(company_id=uuid.UUID(NEW_CO), otp=first,
                        actor_type="company_user", actor_id=ACTOR)
    # The superseded row is invalidated, so only one is live.
    live = [r for r in db.store["company_domain_verifications"]
            if not r["verified_at"] and not r["invalidated_at"]]
    assert len(live) == 1
    assert second != first


def test_a_failed_send_leaves_no_live_code(service, db, monkeypatch) -> None:
    """A code nobody received proves nothing, and would block the next request
    through the one-live index."""
    seed_company(db)

    def explode(**kwargs):
        raise RuntimeError("smtp is down")

    monkeypatch.setattr(service._notifier, "send_otp", explode)

    with pytest.raises(RuntimeError):
        issue(service)

    rows = db.store["company_domain_verifications"]
    assert rows and rows[0]["invalidated_at"] is not None
    assert rows[0]["invalidation_reason"] == "delivery_failed"


# -----------------------------------------------------------------------------
# Audit
# -----------------------------------------------------------------------------


def test_the_audit_records_the_domain_not_the_mailbox(service, db, notifier) -> None:
    """The domain is the company's public identity; the address is a person's
    mailbox, and the audit log is read by people who do not need it."""
    seed_company(db)
    issue(service, f"personal.name@{CORPORATE}")
    service.confirm(company_id=uuid.UUID(NEW_CO), otp=notifier.otps[-1],
                    actor_type="company_user", actor_id=ACTOR)

    entries = [r for r in db.store["audit_log"] if "domain_verif" in r["action"]]
    assert {e["action"] for e in entries} >= {
        "company.domain_verification_sent",
        "company.domain_verified",
    }
    for entry in entries:
        assert "personal.name" not in str(entry.get("metadata"))
