"""Managing colleagues: revoking an invitation, changing a role or branch,
and stopping someone's access.

THREE PROPERTIES CARRY THE WEIGHT

**Cross-company attempts answer 404, not 403.** Every one of these routes
takes an id in its path, and an id is guessable in a way an email is not. A
403 would confirm that the row exists, which tells one company that a given
person or invitation belongs to another. So each route is exercised with an id
belonging to a different company, and the write is checked not to have
happened.

**A branch must be the company's own, and open.** Assigning another company's
branch would scope somebody to rows they can never see, and the mismatch would
surface only as an empty queue - the hardest kind of bug to report. An
archived branch would route their work to a list nobody reads.

**Nobody can lock a company out of its own account.** The owner's role cannot
be changed and the owner cannot be disabled; an admin cannot demote or disable
themselves. Each of those is a request that would succeed and then remove the
ability to undo it.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.exceptions import NotFoundError
from app.services.audit_service import AuditService
from app.services.invite_service import (
    InviteAlreadyAcceptedError,
    InviteNotFoundError,
    InviteNotOutstandingError,
    InviteService,
)
from app.services.notifications import NotificationSender
from app.services.team_service import (
    BranchNotUsableError,
    CannotChangeOwnRoleError,
    CannotChangeOwnerError,
    CannotDisableSelfError,
    RoleNotSettableError,
    TeamService,
)
from tests.test_consent import CapturingNotifier
from tests.test_transfer import NEW_CO, OTHER_CO, StubClient, db  # noqa: F401

MUMBAI = "77777777-0000-0000-0000-000000000001"
PUNE = "77777777-0000-0000-0000-000000000002"
CLOSED = "77777777-0000-0000-0000-000000000003"
# A branch belonging to OTHER_CO.
THEIR_BRANCH = "77777777-0000-0000-0000-00000000000f"

OWNER = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
ADMIN = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000002")
MEMBER = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000003")
# Somebody at OTHER_CO.
STRANGER = uuid.UUID("bbbbbbbb-0000-0000-0000-000000000001")

OUR_INVITE = "cccccccc-0000-0000-0000-000000000001"
THEIR_INVITE = "cccccccc-0000-0000-0000-00000000000f"
ACCEPTED_INVITE = "cccccccc-0000-0000-0000-000000000002"
CANCELLED_INVITE = "cccccccc-0000-0000-0000-000000000003"


@pytest.fixture
def team(db: StubClient) -> TeamService:
    return TeamService(db, AuditService(db))


@pytest.fixture
def invites(db: StubClient) -> InviteService:
    notifier: NotificationSender = CapturingNotifier()
    return InviteService(db, AuditService(db), notifier)


@pytest.fixture(autouse=True)
def seed(db: StubClient) -> None:
    db.store["company_locations"] = [
        {"id": MUMBAI, "company_id": NEW_CO, "name": "Mumbai", "code": None,
         "archived_at": None},
        {"id": PUNE, "company_id": NEW_CO, "name": "Pune", "code": "PNQ",
         "archived_at": None},
        {"id": CLOSED, "company_id": NEW_CO, "name": "Surat", "code": None,
         "archived_at": "2026-01-01T00:00:00+00:00"},
        {"id": THEIR_BRANCH, "company_id": OTHER_CO, "name": "Their Office",
         "code": None, "archived_at": None},
    ]
    db.store["company_users"] = [
        {"id": str(OWNER), "company_id": NEW_CO, "email": "owner@new.example",
         "full_name": "Priya Nair", "role": "owner", "location_id": None,
         "disabled_at": None, "disabled_reason": None,
         "email_verified_at": "2026-09-01T00:00:00+00:00",
         "last_login_at": None, "failed_attempts": 0, "locked_until": None,
         "password_hash": "x", "sessions_valid_from": None,
         "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": str(ADMIN), "company_id": NEW_CO, "email": "admin@new.example",
         "full_name": "Meera Iyer", "role": "admin", "location_id": MUMBAI,
         "disabled_at": None, "disabled_reason": None,
         "email_verified_at": "2026-09-02T00:00:00+00:00",
         "last_login_at": None, "failed_attempts": 0, "locked_until": None,
         "password_hash": "x", "sessions_valid_from": None,
         "created_at": "2026-09-02T00:00:00+00:00"},
        {"id": str(MEMBER), "company_id": NEW_CO, "email": "ravi@new.example",
         "full_name": "Ravi Kumar", "role": "member", "location_id": MUMBAI,
         "disabled_at": None, "disabled_reason": None,
         "email_verified_at": None, "last_login_at": None,
         "failed_attempts": 4, "locked_until": "2026-10-01T00:00:00+00:00",
         "password_hash": "x", "sessions_valid_from": None,
         "created_at": "2026-09-03T00:00:00+00:00"},
        {"id": str(STRANGER), "company_id": OTHER_CO, "email": "x@other.example",
         "full_name": "Outsider", "role": "admin", "location_id": None,
         "disabled_at": None, "disabled_reason": None,
         "email_verified_at": None, "last_login_at": None,
         "failed_attempts": 0, "locked_until": None,
         "password_hash": "x", "sessions_valid_from": None,
         "created_at": "2026-09-04T00:00:00+00:00"},
    ]

    def invite_row(iid: str, company: str, **over) -> dict:
        row = {
            "id": iid, "company_id": company, "email": f"{iid[:8]}@new.example",
            "full_name": "Invitee", "role": "member", "location_id": MUMBAI,
            "invited_by": str(OWNER), "token_hash": "t" * 64,
            "expires_at": "2099-01-01T00:00:00+00:00", "password_hash": None,
            "otp_hash": None, "otp_sent_at": None, "otp_expires_at": None,
            "otp_attempts": 0, "otp_sends": 0, "consumed_at": None,
            "invalidated_at": None, "invalidation_reason": None,
            "password_set_at": None, "created_at": "2026-10-01T00:00:00+00:00",
        }
        row.update(over)
        return row

    db.store["company_user_invites"] = [
        invite_row(OUR_INVITE, NEW_CO),
        invite_row(THEIR_INVITE, OTHER_CO),
        invite_row(ACCEPTED_INVITE, NEW_CO,
                   consumed_at="2026-10-02T00:00:00+00:00",
                   password_set_at="2026-10-02T00:00:00+00:00"),
        invite_row(CANCELLED_INVITE, NEW_CO,
                   invalidated_at="2026-10-02T00:00:00+00:00",
                   invalidation_reason="revoked_by_admin"),
    ]


def revoke(invites, invite_id: str, company: str = NEW_CO) -> dict:
    return invites.revoke_invite(
        invite_id=uuid.UUID(invite_id),
        company_id=uuid.UUID(company),
        actor_type="company_user",
        actor_id=OWNER,
    )


def update(team, user, *, company: str = NEW_CO, acting=OWNER, **kwargs) -> dict:
    return team.update_company_user(
        user_id=user,
        company_id=uuid.UUID(company),
        actor_type="company_user",
        actor_id=acting,
        acting_user_id=acting,
        **kwargs,
    )


def set_disabled(team, user, disabled: bool, *, company: str = NEW_CO,
                 acting=OWNER, reason=None) -> dict:
    return team.set_company_user_disabled(
        user_id=user,
        company_id=uuid.UUID(company),
        disabled=disabled,
        actor_type="company_user",
        actor_id=acting,
        acting_user_id=acting,
        reason=reason,
    )


def row_for(db: StubClient, user) -> dict:
    return next(u for u in db.store["company_users"] if u["id"] == str(user))


# -----------------------------------------------------------------------------
# Revoking an invitation
# -----------------------------------------------------------------------------


def test_revoking_invalidates_rather_than_deletes(invites, db) -> None:
    """An invitation that was sent and withdrawn is a thing that happened to
    somebody's address, and the company's record should keep saying so."""
    revoke(invites, OUR_INVITE)

    row = next(i for i in db.store["company_user_invites"] if i["id"] == OUR_INVITE)
    assert row["invalidated_at"] is not None
    assert row["invalidation_reason"] == "revoked_by_admin"
    # Still there.
    assert len(db.store["company_user_invites"]) == 4


def test_a_revoked_invitation_reads_as_cancelled(invites, db) -> None:
    revoke(invites, OUR_INVITE)

    listed = {i["id"]: i["status"] for i in invites.list_invites(uuid.UUID(NEW_CO))}
    assert listed[OUR_INVITE] == "cancelled"


def test_another_companys_invitation_is_not_found(invites, db) -> None:
    """404, not 403: an id is guessable, and refusing would confirm that this
    invitation exists somewhere."""
    with pytest.raises(InviteNotFoundError):
        revoke(invites, THEIR_INVITE)

    # And it is untouched.
    row = next(i for i in db.store["company_user_invites"] if i["id"] == THEIR_INVITE)
    assert row["invalidated_at"] is None


def test_an_accepted_invitation_cannot_be_revoked(invites, db) -> None:
    """The account exists. Reporting success would describe access that is
    still there as removed."""
    with pytest.raises(InviteAlreadyAcceptedError):
        revoke(invites, ACCEPTED_INVITE)


def test_revoking_twice_is_refused(invites, db) -> None:
    with pytest.raises(InviteNotOutstandingError):
        revoke(invites, CANCELLED_INVITE)


def test_revoking_is_audited_without_the_address(invites, db) -> None:
    revoke(invites, OUR_INVITE)

    entry = next(r for r in db.store["audit_log"] if r["action"] == "invite.revoked")
    assert entry["actor_type"] == "company_user"
    assert entry["actor_id"] is not None
    assert "@" not in str(entry.get("metadata"))


# -----------------------------------------------------------------------------
# Changing a role
# -----------------------------------------------------------------------------


def test_a_member_can_be_promoted_to_admin(team, db) -> None:
    result = update(team, MEMBER, role="admin")

    assert result["role"] == "admin"
    assert row_for(db, MEMBER)["role"] == "admin"


def test_the_owners_role_cannot_be_changed(team, db) -> None:
    """There is one owner, and handing it over is a different operation.

    Acted by the ADMIN, not the owner. The first version of this had the
    owner changing their own role, so the self-demotion guard fired and the
    owner protection was never the thing under test - sabotaging it still
    failed this test, which is how the imprecision hid.
    """
    with pytest.raises(CannotChangeOwnerError):
        update(team, OWNER, role="admin", acting=ADMIN)

    assert row_for(db, OWNER)["role"] == "owner"


def test_nobody_can_be_made_an_owner(team, db) -> None:
    with pytest.raises(RoleNotSettableError):
        update(team, MEMBER, role="owner")

    assert row_for(db, MEMBER)["role"] == "member"


def test_you_cannot_change_your_own_role(team, db) -> None:
    """An admin demoting themselves loses this endpoint in the same request."""
    with pytest.raises(CannotChangeOwnRoleError):
        update(team, ADMIN, role="member", acting=ADMIN)

    assert row_for(db, ADMIN)["role"] == "admin"


def test_another_companys_user_is_not_found(team, db) -> None:
    with pytest.raises(NotFoundError):
        update(team, STRANGER, role="member")

    assert row_for(db, STRANGER)["role"] == "admin"


# -----------------------------------------------------------------------------
# Changing a branch
# -----------------------------------------------------------------------------


def test_a_branch_can_be_changed(team, db) -> None:
    result = update(team, MEMBER, location_id=uuid.UUID(PUNE), change_location=True)

    assert result["location_id"] == PUNE
    assert result["location_name"] == "Pune"
    assert row_for(db, MEMBER)["location_id"] == PUNE


def test_a_branch_can_be_cleared(team, db) -> None:
    """Which returns them to seeing everything, because an unassigned person
    is not restricted."""
    result = update(team, MEMBER, location_id=None, change_location=True)

    assert result["location_id"] is None
    assert row_for(db, MEMBER)["location_id"] is None


def test_editing_only_the_role_leaves_the_branch_alone(team, db) -> None:
    """The ambiguity this guards against.

    "leave the branch alone" and "set it to nothing" both arrive as
    location_id=None, so a service that did not distinguish them would
    unroute somebody every time an admin changed a role - and they would then
    see an empty queue with no explanation.
    """
    update(team, MEMBER, role="admin")

    assert row_for(db, MEMBER)["location_id"] == MUMBAI


def test_another_companys_branch_is_refused(team, db) -> None:
    """It would scope them to rows they can never see, and the mismatch would
    surface only as an empty queue."""
    with pytest.raises(BranchNotUsableError):
        update(team, MEMBER, location_id=uuid.UUID(THEIR_BRANCH),
               change_location=True)

    assert row_for(db, MEMBER)["location_id"] == MUMBAI


def test_an_archived_branch_is_refused(team, db) -> None:
    """It would route their work to a list nobody reads."""
    with pytest.raises(BranchNotUsableError):
        update(team, MEMBER, location_id=uuid.UUID(CLOSED), change_location=True)

    assert row_for(db, MEMBER)["location_id"] == MUMBAI


def test_a_branch_change_is_audited_with_both_sides(team, db) -> None:
    """It changes which employees' documents this person can see."""
    update(team, MEMBER, location_id=uuid.UUID(PUNE), change_location=True)

    entry = next(
        r for r in db.store["audit_log"]
        if r["action"] == "company_user.branch_changed"
    )
    assert entry["metadata"] == {"from": MUMBAI, "to": PUNE}
    # Ids, not names: the log is read by people who need not know who is who.
    assert "Ravi" not in str(entry["metadata"])


def test_a_change_that_changes_nothing_writes_nothing(team, db) -> None:
    """An audit entry describing a change that did not happen is worse than
    no entry."""
    update(team, MEMBER, role="member", location_id=uuid.UUID(MUMBAI),
           change_location=True)

    assert not [
        r for r in db.store["audit_log"]
        if r["action"].startswith("company_user.")
    ]


# -----------------------------------------------------------------------------
# Disabling and restoring access
# -----------------------------------------------------------------------------


def test_disabling_stops_access_immediately(team, db) -> None:
    """load_company_user re-reads the row on every request and resolves a
    disabled account to nothing, so an open session stops working."""
    from app.services.user_service import UserService

    result = set_disabled(team, MEMBER, True, reason="Left the company")

    assert result["disabled"] is True
    assert row_for(db, MEMBER)["disabled_reason"] == "Left the company"
    assert UserService(db).load_company_user(MEMBER) is None


def test_restoring_clears_the_lockout_too(team, db) -> None:
    """The seeded member is locked out. A restored account that still refused
    the password would look broken."""
    set_disabled(team, MEMBER, True)

    set_disabled(team, MEMBER, False)

    row = row_for(db, MEMBER)
    assert row["disabled_at"] is None
    assert row["disabled_reason"] is None
    assert row["failed_attempts"] == 0
    assert row["locked_until"] is None


def test_the_owner_cannot_be_disabled(team, db) -> None:
    """It would lock the company out of its own account.

    Acted by the ADMIN for the same reason as the role test above: with the
    owner acting on themselves, the self-disable guard answers first.
    """
    with pytest.raises(CannotChangeOwnerError):
        set_disabled(team, OWNER, True, acting=ADMIN)

    assert row_for(db, OWNER)["disabled_at"] is None


def test_you_cannot_disable_yourself(team, db) -> None:
    with pytest.raises(CannotDisableSelfError):
        set_disabled(team, ADMIN, True, acting=ADMIN)

    assert row_for(db, ADMIN)["disabled_at"] is None


def test_you_can_restore_yourself_in_principle(team, db) -> None:
    """The self check applies only to disabling. Enabling your own account is
    unreachable in practice - a disabled session cannot authenticate - and
    refusing it would be a rule about a request nobody can make."""
    set_disabled(team, MEMBER, True)

    result = set_disabled(team, MEMBER, False, acting=MEMBER)

    assert result["disabled"] is False


def test_another_companys_user_cannot_be_disabled(team, db) -> None:
    with pytest.raises(NotFoundError):
        set_disabled(team, STRANGER, True)

    assert row_for(db, STRANGER)["disabled_at"] is None


def test_the_reason_is_stored_but_not_audited(team, db) -> None:
    """Free text about a person. The log records that one was given."""
    set_disabled(team, MEMBER, True, reason="Dismissed for cause")

    entry = next(
        r for r in db.store["audit_log"] if r["action"] == "company_user.disabled"
    )
    assert entry["metadata"] == {"reason_given": True}
    assert "Dismissed" not in str(entry)
    assert row_for(db, MEMBER)["disabled_reason"] == "Dismissed for cause"


def test_each_action_is_audited_with_an_identified_actor(team, db) -> None:
    update(team, MEMBER, role="admin")
    set_disabled(team, MEMBER, True)
    set_disabled(team, MEMBER, False)

    actions = [
        r["action"] for r in db.store["audit_log"]
        if r["action"].startswith("company_user.")
    ]
    assert actions == [
        "company_user.role_changed",
        "company_user.disabled",
        "company_user.enabled",
    ]
    for entry in db.store["audit_log"]:
        if entry["action"].startswith("company_user."):
            assert entry["actor_type"] == "company_user"
            assert entry["actor_id"] is not None
