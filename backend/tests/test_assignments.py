"""The claim queue: who inside a company is handling a transfer.

Two properties carry the most weight here.

A claim is INTERNAL. The releasing company and the receiving company each
queue the same transfer separately, and neither may see the other's
assignment - who covers which branch is staffing information, and the
counterparty has no use for it that justifies the leak. If that ever broke,
every transfer response would quietly start naming the other side's staff.

A claim NAMES A PERSON. claimed_by is NOT NULL, so an API key cannot claim.
A queue entry with nobody behind it cannot be chased up or handed over, and
the same reasoning makes audit_log refuse an unidentified actor.

The race is settled by the database, not by this code: both of two
simultaneous claims pass any pre-check, so the partial unique index is the
only thing that can decide.
"""

from __future__ import annotations

import uuid

import pytest

from app.services.assignment_service import (
    AlreadyClaimedError,
    AssigneeNotFoundError,
    AssignmentService,
    ClaimRequiresAPersonError,
    NotClaimableError,
    NotClaimedError,
    NotYoursToReleaseError,
)
from app.core.exceptions import NotFoundError
from app.services.audit_service import AuditService
from tests.test_transfer import NEW_CO, OLD_CO, OTHER_CO, StubClient, db  # noqa: F401

TRANSFER = "33333333-3333-3333-3333-333333333333"

# Two colleagues at the receiving company, and one admin.
PRIYA = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
RAVI = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000002")
BOSS = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000003")
# Somebody at an unrelated company.
STRANGER = uuid.UUID("bbbbbbbb-0000-0000-0000-000000000001")
# The releasing company's own HR user.
SABITA = uuid.UUID("cccccccc-0000-0000-0000-000000000001")


@pytest.fixture
def service(db: StubClient) -> AssignmentService:
    return AssignmentService(db, AuditService(db))


@pytest.fixture(autouse=True)
def seed(db: StubClient) -> None:
    db.store["transfers"] = [
        {
            "id": TRANSFER,
            "from_company_id": OLD_CO,
            "to_company_id": NEW_CO,
            "status": "in_progress",
        }
    ]
    db.store["company_users"] = [
        {"id": str(PRIYA), "company_id": NEW_CO, "email": "priya@newemployer.example",
         "full_name": "Priya Nair", "role": "member", "disabled_at": None},
        {"id": str(RAVI), "company_id": NEW_CO, "email": "ravi@newemployer.example",
         "full_name": "Ravi Kumar", "role": "member", "disabled_at": None},
        {"id": str(BOSS), "company_id": NEW_CO, "email": "boss@newemployer.example",
         "full_name": "Meera Iyer", "role": "admin", "disabled_at": None},
        {"id": str(STRANGER), "company_id": OTHER_CO, "email": "x@unrelated.example",
         "full_name": "Outsider", "role": "admin", "disabled_at": None},
        {"id": str(SABITA), "company_id": OLD_CO, "email": "hr@oldemployer.example",
         "full_name": "Sabita Das", "role": "owner", "disabled_at": None},
    ]


def claim(service, user=PRIYA, company=NEW_CO, transfer=TRANSFER) -> dict:
    return service.claim(
        transfer_id=uuid.UUID(transfer),
        company_id=uuid.UUID(company),
        actor_type="company_user",
        actor_id=user,
        user_id=user,
        request_id=None,
    )


# -----------------------------------------------------------------------------
# Claiming
# -----------------------------------------------------------------------------


def test_a_claim_names_the_person_holding_it(service, db) -> None:
    result = claim(service)

    assert result["claimed_by"] == str(PRIYA)
    assert result["claimed_by_name"] == "Priya Nair"
    assert result["released_at"] is None


def test_an_api_key_cannot_claim(service, db) -> None:
    """A key has nobody behind it, so there would be nobody to name.

    Not a permissions question - the row would be unusable. This is the same
    rule audit_log applies to a non-system actor.
    """
    with pytest.raises(ClaimRequiresAPersonError):
        service.claim(
            transfer_id=uuid.UUID(TRANSFER),
            company_id=uuid.UUID(NEW_CO),
            actor_type="api_client",
            actor_id=uuid.uuid4(),
            # What an API-key request actually carries.
            user_id=None,
            request_id=None,
        )

    assert db.store.get("transfer_assignments", []) == []


def test_a_second_claim_is_refused_and_names_the_holder(service, db) -> None:
    """The partial unique index decides, because nothing else can.

    Both of two simultaneous requests pass any "is it claimed?" check this
    code could write - neither can see the other.
    """
    claim(service, user=PRIYA)

    with pytest.raises(AlreadyClaimedError) as caught:
        claim(service, user=RAVI)

    # The loser needs somebody to ask, so the holder is named.
    assert "Priya Nair" in str(caught.value.message)
    live = [r for r in db.store["transfer_assignments"] if not r["released_at"]]
    assert len(live) == 1


def test_a_finished_transfer_cannot_be_claimed(service, db) -> None:
    """A queue full of completed requests is a queue nobody reads."""
    db.store["transfers"][0]["status"] = "completed"

    with pytest.raises(NotClaimableError):
        claim(service)


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled", "expired"])
def test_every_terminal_status_is_refused(service, db, status: str) -> None:
    db.store["transfers"][0]["status"] = status

    with pytest.raises(NotClaimableError):
        claim(service)


def test_a_company_that_is_not_a_party_gets_not_found(service, db) -> None:
    """404 and not 403.

    A 403 would confirm the transfer exists, which tells an outsider that two
    named companies are doing business.
    """
    with pytest.raises(NotFoundError):
        service.claim(
            transfer_id=uuid.UUID(TRANSFER),
            company_id=uuid.UUID(OTHER_CO),
            actor_type="company_user",
            actor_id=STRANGER,
            user_id=STRANGER,
            request_id=None,
        )

    assert db.store.get("transfer_assignments", []) == []


def test_both_parties_queue_the_same_transfer_independently(service, db) -> None:
    """Each side has its own work: one uploads, the other collects."""
    claim(service, user=PRIYA, company=NEW_CO)
    claim(service, user=SABITA, company=OLD_CO)

    live = [r for r in db.store["transfer_assignments"] if not r["released_at"]]
    assert len(live) == 2
    assert {r["company_id"] for r in live} == {NEW_CO, OLD_CO}


# -----------------------------------------------------------------------------
# The counterparty must not see it
# -----------------------------------------------------------------------------


def test_the_other_company_does_not_see_the_claim(service, db) -> None:
    """The property that would leak staffing on every transfer response."""
    claim(service, user=PRIYA, company=NEW_CO)

    mine = service.for_transfer(
        transfer_id=uuid.UUID(TRANSFER), company_id=uuid.UUID(NEW_CO)
    )
    theirs = service.for_transfer(
        transfer_id=uuid.UUID(TRANSFER), company_id=uuid.UUID(OLD_CO)
    )

    assert mine["claimed_by_name"] == "Priya Nair"
    # The releasing company sees nothing, not a redacted something.
    assert theirs is None


def test_the_list_view_is_scoped_the_same_way(service, db) -> None:
    claim(service, user=PRIYA, company=NEW_CO)

    mine = service.for_transfers(
        transfer_ids=[uuid.UUID(TRANSFER)], company_id=uuid.UUID(NEW_CO)
    )
    theirs = service.for_transfers(
        transfer_ids=[uuid.UUID(TRANSFER)], company_id=uuid.UUID(OLD_CO)
    )

    assert mine[TRANSFER]["claimed_by_name"] == "Priya Nair"
    assert theirs == {}


def test_an_unclaimed_transfer_reads_as_unclaimed(service, db) -> None:
    assert service.for_transfer(
        transfer_id=uuid.UUID(TRANSFER), company_id=uuid.UUID(NEW_CO)
    ) is None


# -----------------------------------------------------------------------------
# Releasing
# -----------------------------------------------------------------------------


def release(service, user=PRIYA, role="member", reason=None) -> dict:
    return service.release(
        transfer_id=uuid.UUID(TRANSFER),
        company_id=uuid.UUID(NEW_CO),
        actor_type="company_user",
        actor_id=user,
        user_id=user,
        role=role,
        reason=reason,
        request_id=None,
    )


def test_releasing_your_own_claim_frees_it(service, db) -> None:
    claim(service, user=PRIYA)

    result = release(service, user=PRIYA)

    assert result["released_at"] is not None
    assert service.for_transfer(
        transfer_id=uuid.UUID(TRANSFER), company_id=uuid.UUID(NEW_CO)
    ) is None


def test_a_member_cannot_release_a_colleagues_claim(service, db) -> None:
    """403, not 404: the caller is a colleague and already knows it exists."""
    claim(service, user=PRIYA)

    with pytest.raises(NotYoursToReleaseError):
        release(service, user=RAVI, role="member")

    live = [r for r in db.store["transfer_assignments"] if not r["released_at"]]
    assert len(live) == 1


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_admin_can_take_a_claim_off_a_colleague(service, db, role: str) -> None:
    """How work held by somebody on leave gets freed.

    Deliberately a person's decision: an automatic sweep would release work
    that is genuinely in progress.
    """
    claim(service, user=PRIYA)

    release(service, user=BOSS, role=role, reason="On leave until the 20th")

    row = db.store["transfer_assignments"][0]
    assert row["released_at"] is not None
    # Who ended it, which is the question asked in a dispute.
    assert row["released_by"] == str(BOSS)
    assert row["release_reason"] == "On leave until the 20th"


def test_releasing_nothing_is_refused(service, db) -> None:
    with pytest.raises(NotClaimedError):
        release(service, user=PRIYA)


def test_a_released_row_is_kept(service, db) -> None:
    """A release is not an undo.

    Who held a request and who took it off them is exactly what gets asked
    after something goes wrong, so the row stays.
    """
    claim(service, user=PRIYA)
    release(service, user=PRIYA)
    claim(service, user=RAVI)

    rows = db.store["transfer_assignments"]
    assert len(rows) == 2
    assert [bool(r["released_at"]) for r in rows] == [True, False]


def test_the_same_transfer_can_be_claimed_again_after_release(service, db) -> None:
    """The index is partial, so a released row does not block the next claim."""
    claim(service, user=PRIYA)
    release(service, user=PRIYA)

    result = claim(service, user=RAVI)

    assert result["claimed_by"] == str(RAVI)


# -----------------------------------------------------------------------------
# Reassigning
# -----------------------------------------------------------------------------


def reassign(service, to_user=RAVI, by=BOSS, role="admin", reason=None) -> dict:
    return service.reassign(
        transfer_id=uuid.UUID(TRANSFER),
        company_id=uuid.UUID(NEW_CO),
        to_user_id=to_user,
        actor_type="company_user",
        actor_id=by,
        user_id=by,
        role=role,
        reason=reason,
        request_id=None,
    )


def test_an_admin_moves_a_claim_to_a_colleague(service, db) -> None:
    claim(service, user=PRIYA)

    result = reassign(service, to_user=RAVI)

    assert result["claimed_by"] == str(RAVI)
    live = [r for r in db.store["transfer_assignments"] if not r["released_at"]]
    # One operation, so the live index never sees two rows.
    assert len(live) == 1
    assert live[0]["claimed_by"] == str(RAVI)


def test_a_member_cannot_reassign(service, db) -> None:
    claim(service, user=PRIYA)

    with pytest.raises(NotYoursToReleaseError):
        reassign(service, to_user=RAVI, by=PRIYA, role="member")


def test_an_unclaimed_transfer_can_be_assigned_directly(service, db) -> None:
    """Routing an unassigned request is the normal admin action, not an edge."""
    result = reassign(service, to_user=RAVI)

    assert result["claimed_by"] == str(RAVI)


def test_a_transfer_cannot_be_assigned_to_another_companys_user(service, db) -> None:
    """The composite foreign key refuses this in the database too.

    Checked here as well because the service can give a message that names the
    problem, where a constraint violation cannot.
    """
    with pytest.raises(AssigneeNotFoundError):
        reassign(service, to_user=STRANGER)

    assert db.store.get("transfer_assignments", []) == []


def test_a_disabled_colleague_cannot_be_given_work(service, db) -> None:
    db.store["company_users"][1]["disabled_at"] = "2026-01-01T00:00:00+00:00"

    with pytest.raises(AssigneeNotFoundError):
        reassign(service, to_user=RAVI)


def test_reassigning_to_the_current_holder_invents_no_release(service, db) -> None:
    """Doing nothing is the honest outcome.

    Churning the row would record a release that did not happen, and the
    history is read later as if it were true.
    """
    claim(service, user=PRIYA)

    result = reassign(service, to_user=PRIYA)

    assert result["claimed_by"] == str(PRIYA)
    assert len(db.store["transfer_assignments"]) == 1
    assert db.store["transfer_assignments"][0]["released_at"] is None


def test_a_finished_transfer_cannot_be_reassigned(service, db) -> None:
    db.store["transfers"][0]["status"] = "cancelled"

    with pytest.raises(NotClaimableError):
        reassign(service, to_user=RAVI)


# -----------------------------------------------------------------------------
# Audit
# -----------------------------------------------------------------------------


def test_each_action_is_audited_with_an_identified_actor(service, db) -> None:
    """audit_log refuses any non-system actor without an id, and
    AuditService never raises - so a wrong pair is lost in silence.
    """
    claim(service, user=PRIYA)
    release(service, user=BOSS, role="admin")
    reassign(service, to_user=RAVI)

    entries = [r for r in db.store["audit_log"] if r["action"].startswith("transfer.")]
    actions = [e["action"] for e in entries]
    assert actions == [
        "transfer.claimed",
        "transfer.released",
        "transfer.reassigned",
    ]
    for entry in entries:
        assert entry["actor_type"] == "company_user"
        assert entry["actor_id"] is not None
        assert entry["transfer_id"] == TRANSFER


def test_the_audit_does_not_record_colleagues_names(service, db) -> None:
    """The audit log is read by people who have no need to know who works
    where; an id identifies without describing."""
    claim(service, user=PRIYA)
    reassign(service, to_user=RAVI)

    entries = [r for r in db.store["audit_log"] if r["action"].startswith("transfer.")]
    for entry in entries:
        assert "Priya" not in str(entry.get("metadata"))
        assert "Ravi" not in str(entry.get("metadata"))


def test_a_release_records_whether_it_was_a_hand_back(service, db) -> None:
    claim(service, user=PRIYA)
    release(service, user=PRIYA)
    claim(service, user=RAVI)
    release(service, user=BOSS, role="admin")

    released = [
        r for r in db.store["audit_log"] if r["action"] == "transfer.released"
    ]
    assert [e["metadata"]["own_claim"] for e in released] == [True, False]
