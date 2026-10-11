"""Inviting a colleague.

Three properties carry the weight.

**No account exists until both steps are done.** company_users.email is
globally unique, so an account created when the invite is sent would occupy
that address whether or not anyone accepted - permanently blocking a re-invite,
with a password somebody else chose.

**The invitation does not say who works where.** Emails are unique across the
whole platform, so "that address already has an account" would tell one company
about another's staff. The response is the same either way.

**The token answers one way.** Expired, consumed, superseded and never-existed
are indistinguishable, so a guessed token reveals nothing about whether it was
ever real.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import settings
from app.core.hashing import hash_secret
from app.services.audit_service import AuditService
from app.services.invite_service import (
    InviteNotFoundError,
    InviteRoleError,
    InviteService,
    OtpAttemptsExhaustedError,
    OtpInvalidError,
    OtpRequiredError,
)
from app.services.location_service import LocationService
from tests.test_consent import CapturingNotifier
from tests.test_transfer import ACTOR, NEW_CO, OLD_CO, StubClient, db  # noqa: F401

# Meets the shared policy, which the invite flow applies through
# UserService rather than a second copy of the rules.
PASSWORD = "A-Perfectly-Fine-Password-42"


@pytest.fixture
def notifier() -> CapturingNotifier:
    return CapturingNotifier()


@pytest.fixture
def service(db: StubClient, notifier: CapturingNotifier) -> InviteService:
    return InviteService(db, AuditService(db), notifier)


@pytest.fixture(autouse=True)
def _company(db: StubClient) -> None:
    for company_id, name in ((NEW_CO, "New Co"), (OLD_CO, "Old Co")):
        db.store["companies"].append(
            {"id": company_id, "legal_name": name, "status": "verified"}
        )


def invite(service: InviteService, email: str = "new.person@example.com",
           role: str = "member", location_id=None, company: str = NEW_CO) -> dict:
    return service.create_invite(
        company_id=uuid.UUID(company),
        email=email,
        full_name="New Person",
        role=role,
        location_id=location_id,
        # The acting credential, and separately the person. They travel
        # together because audit_log refuses a company_user with no id, and
        # apart because invited_by names a colleague while actor_* names
        # whatever authenticated.
        actor_type="company_user",
        actor_id=ACTOR,
        invited_by=ACTOR,
        inviter_name="boss@example.com",
        company_name="New Co",
    )


def token_of(notifier: CapturingNotifier) -> str:
    """The token as the invitee receives it: out of the email, not the row."""
    return notifier.invites[-1]["url"].rsplit("/", 1)[1]


def accept(service: InviteService, notifier: CapturingNotifier,
           token: str, password: str = PASSWORD) -> dict:
    service.set_password(token=token, password=password)
    return service.confirm(token=token, otp=notifier.otps[-1])


# -----------------------------------------------------------------------------
# The whole way through
# -----------------------------------------------------------------------------


def test_an_invitation_becomes_an_account(service, notifier, db) -> None:
    invite(service)
    assert len(db.store["company_users"]) == 0, "no account before acceptance"

    user = accept(service, notifier, token_of(notifier))

    assert user["email"] == "new.person@example.com"
    assert user["role"] == "member"
    assert len(db.store["company_users"]) == 1


def test_the_account_is_created_verified(service, notifier, db) -> None:
    """email_verified_at finally means something: a code arrived at it.

    The column existed and nothing ever wrote it. The only caller that can set
    it honestly is one that has just watched the person receive a code.
    """
    invite(service)
    accept(service, notifier, token_of(notifier))

    assert db.store["company_users"][0]["email_verified_at"] is not None


def test_the_invited_branch_is_carried_onto_the_account(service, notifier, db) -> None:
    branch = LocationService(db, AuditService(db)).create_location(
        company_id=uuid.UUID(NEW_CO), name="Mumbai", actor_id=ACTOR
    )
    invite(service, location_id=uuid.UUID(branch["id"]))

    accept(service, notifier, token_of(notifier))

    assert db.store["company_users"][0]["location_id"] == branch["id"]


def test_no_account_exists_after_only_setting_a_password(service, notifier, db) -> None:
    """The link proves an email was opened. The code proves the mailbox is
    still theirs at the moment a credential is made."""
    invite(service)
    service.set_password(token=token_of(notifier), password=PASSWORD)

    assert len(db.store["company_users"]) == 0
    assert notifier.otps, "a code must have been sent"


def test_the_password_is_never_stored_in_the_clear(service, notifier, db) -> None:
    invite(service)
    service.set_password(token=token_of(notifier), password=PASSWORD)

    stored = db.store["company_user_invites"][0]["password_hash"]
    assert PASSWORD not in str(stored)
    assert stored.startswith("$argon2")


def test_the_held_password_is_dropped_once_the_account_exists(
    service, notifier, db
) -> None:
    """Keeping it would leave a working credential on a row nothing needs."""
    invite(service)
    accept(service, notifier, token_of(notifier))

    row = db.store["company_user_invites"][0]
    assert row["password_hash"] is None
    assert row["otp_hash"] is None
    assert row["consumed_at"] is not None


# -----------------------------------------------------------------------------
# What an invitation must not disclose
# -----------------------------------------------------------------------------


def test_inviting_an_address_that_already_has_an_account_is_silent(
    service, notifier, db
) -> None:
    """Emails are unique platform-wide, so this would say where someone works.

    No invitation is created, no email is sent, and the caller cannot tell the
    difference.
    """
    db.store.setdefault("company_users", []).append(
        {
            "id": str(uuid.uuid4()),
            "company_id": OLD_CO,
            "email": "taken@example.com",
            "full_name": "Somebody Else",
            "password_hash": hash_secret(PASSWORD),
            "role": "member",
        }
    )

    result = invite(service, email="taken@example.com")

    assert result is None
    assert not notifier.invites
    assert not db.store.get("company_user_invites")


def test_a_failed_send_does_not_leave_a_usable_invitation(service, db, monkeypatch) -> None:
    """D-3 again: a row that exists while the link never arrived.

    The token only reaches the invitee by email, so an invitation whose email
    failed can never be accepted - and must not sit there looking pending.
    """
    def explode(**kwargs):
        raise RuntimeError("smtp is down")

    monkeypatch.setattr(service._notifier, "send_invite", explode)

    with pytest.raises(RuntimeError):
        invite(service)

    rows = db.store["company_user_invites"]
    assert rows and rows[0]["invalidated_at"] is not None
    assert rows[0]["invalidation_reason"] == "delivery_failed"


# -----------------------------------------------------------------------------
# The token answers one way
# -----------------------------------------------------------------------------


def test_an_unknown_token_is_refused(service) -> None:
    with pytest.raises(InviteNotFoundError):
        service.describe_invite(token="a" * 43)


def test_a_consumed_invitation_cannot_be_used_again(service, notifier) -> None:
    invite(service)
    token = token_of(notifier)
    accept(service, notifier, token)

    with pytest.raises(InviteNotFoundError):
        service.describe_invite(token=token)


def test_a_second_invitation_supersedes_the_first(service, notifier, db) -> None:
    """Two live links to one address would both create the account, and only
    one of them is the link the inviter remembers sending."""
    invite(service)
    first = token_of(notifier)

    invite(service)
    second = token_of(notifier)

    with pytest.raises(InviteNotFoundError):
        service.describe_invite(token=first)
    assert service.describe_invite(token=second)["email"] == "new.person@example.com"


def test_an_expired_invitation_is_refused(service, notifier, db) -> None:
    invite(service)
    db.store["company_user_invites"][0]["expires_at"] = "2020-01-01T00:00:00+00:00"

    with pytest.raises(InviteNotFoundError):
        service.describe_invite(token=token_of(notifier))


def test_an_unreadable_expiry_counts_as_expired(service, notifier, db) -> None:
    """On this path a value we cannot interpret must not be read as permission."""
    invite(service)
    db.store["company_user_invites"][0]["expires_at"] = "not a timestamp"

    with pytest.raises(InviteNotFoundError):
        service.describe_invite(token=token_of(notifier))


# -----------------------------------------------------------------------------
# The code
# -----------------------------------------------------------------------------


def test_confirming_without_a_password_is_refused(service, notifier) -> None:
    invite(service)

    with pytest.raises(OtpRequiredError):
        service.confirm(token=token_of(notifier), otp="123456")


def test_a_wrong_code_is_refused_and_counted(service, notifier, db) -> None:
    invite(service)
    token = token_of(notifier)
    service.set_password(token=token, password=PASSWORD)

    with pytest.raises(OtpInvalidError):
        service.confirm(token=token, otp="000000")

    assert db.store["company_user_invites"][0]["otp_attempts"] == 1


def test_the_invitation_dies_after_too_many_wrong_codes(service, notifier, db) -> None:
    """Permanent, not a cooldown. A cooldown only slows someone working
    through a six-digit space."""
    invite(service)
    token = token_of(notifier)
    service.set_password(token=token, password=PASSWORD)

    for _ in range(settings.OTP_MAX_ATTEMPTS):
        with pytest.raises((OtpInvalidError, OtpAttemptsExhaustedError)):
            service.confirm(token=token, otp="000000")

    assert db.store["company_user_invites"][0]["invalidated_at"] is not None
    with pytest.raises(InviteNotFoundError):
        service.describe_invite(token=token)


def test_a_correct_code_after_a_wrong_one_still_works(service, notifier) -> None:
    invite(service)
    token = token_of(notifier)
    service.set_password(token=token, password=PASSWORD)

    with pytest.raises(OtpInvalidError):
        service.confirm(token=token, otp="000000")

    user = service.confirm(token=token, otp=notifier.otps[-1])
    assert user["email"] == "new.person@example.com"


# -----------------------------------------------------------------------------
# Roles and branches
# -----------------------------------------------------------------------------


def test_an_invitation_cannot_make_an_owner(service) -> None:
    """There is one owner, and handing it over is a different operation."""
    with pytest.raises(InviteRoleError):
        invite(service, role="owner")


def test_an_admin_may_be_invited(service, notifier, db) -> None:
    invite(service, role="admin")
    user = accept(service, notifier, token_of(notifier))

    assert user["role"] == "admin"


def test_a_branch_from_another_company_is_refused(service, db) -> None:
    """Scoping someone to a branch they can never match would show up only as
    a permanently empty queue."""
    from app.core.exceptions import NotFoundError

    theirs = LocationService(db, AuditService(db)).create_location(
        company_id=uuid.UUID(OLD_CO), name="Their Branch", actor_id=ACTOR
    )

    with pytest.raises(NotFoundError):
        invite(service, location_id=uuid.UUID(theirs["id"]))


# -----------------------------------------------------------------------------
# Audit
# -----------------------------------------------------------------------------


def test_the_audit_records_the_role_but_not_the_address(service, notifier, db) -> None:
    """The company's record of who it granted access to. Read by people who do
    not need the invitee's contact details."""
    invite(service)
    accept(service, notifier, token_of(notifier))

    entries = [r for r in db.store["audit_log"] if r["action"].startswith("invite.")]
    assert {e["action"] for e in entries} >= {"invite.created", "invite.accepted"}
    for entry in entries:
        assert "new.person@example.com" not in str(entry.get("metadata"))
