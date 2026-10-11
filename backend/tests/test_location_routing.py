"""Branch routing: who sees which releases.

The failure this guards against is a member of one branch reading another
branch's transfer. The list view is the obvious half; the DIRECT-ID route is
the half that gets missed, and a test of the list alone would not notice it.
That is exactly C-1 - a gate that existed and was applied to no endpoint - so
`GET /transfers/{id}` is tested separately and deliberately.

Three callers are unrestricted, each for a different reason, and all three are
pinned here because any of them silently becoming restricted would empty
somebody's list: an API key has no branch, an owner or admin bypasses by
design, and a person with no branch is at a company that does not use them.

Only the RELEASING direction is filtered. The employee's branch is a fact
about the former employer's structure and says nothing about which of the
receiving company's branches should handle their own request.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.exceptions import NotFoundError
from app.services.audit_service import AuditService
from app.services.connectors import NullConnector
from app.services.transfer_service import TransferService
from tests.test_transfer import NEW_CO, OLD_CO, StubClient, db  # noqa: F401

MUMBAI = "77777777-0000-0000-0000-000000000001"
CHENNAI = "77777777-0000-0000-0000-000000000002"

# Employees of OLD_CO, which is the releasing company throughout.
ASHA = "66666666-0000-0000-0000-000000000001"   # Mumbai
BHAVNA = "66666666-0000-0000-0000-000000000002"  # Chennai
CHARU = "66666666-0000-0000-0000-000000000003"   # untagged

T_MUMBAI = "33333333-0000-0000-0000-000000000001"
T_CHENNAI = "33333333-0000-0000-0000-000000000002"
T_UNTAGGED = "33333333-0000-0000-0000-000000000003"
# OLD_CO is the RECEIVING company on this one, so the branch rule must not
# touch it.
T_INBOUND = "33333333-0000-0000-0000-000000000004"


@pytest.fixture
def service(db: StubClient) -> TransferService:
    return TransferService(db, AuditService(db), NullConnector())


@pytest.fixture(autouse=True)
def seed(db: StubClient) -> None:
    db.store["company_locations"] = [
        {"id": MUMBAI, "company_id": OLD_CO, "name": "Mumbai", "code": None,
         "archived_at": None},
        {"id": CHENNAI, "company_id": OLD_CO, "name": "Chennai", "code": None,
         "archived_at": None},
    ]
    db.store["employees_ref"] = [
        {"id": ASHA, "source_company_id": OLD_CO, "full_name": "Asha Menon",
         "email": "asha@mail.example", "employee_code": None,
         "employment_start": None, "employment_end": None, "location_id": MUMBAI},
        {"id": BHAVNA, "source_company_id": OLD_CO, "full_name": "Bhavna Rao",
         "email": "bhavna@mail.example", "employee_code": None,
         "employment_start": None, "employment_end": None, "location_id": CHENNAI},
        {"id": CHARU, "source_company_id": OLD_CO, "full_name": "Charu Pillai",
         "email": "charu@mail.example", "employee_code": None,
         "employment_start": None, "employment_end": None, "location_id": None},
    ]

    def transfer(tid: str, employee: str, frm: str, to: str) -> dict:
        return {
            "id": tid, "from_company_id": frm, "to_company_id": to,
            "employee_ref_id": employee,
            "requested_documents": ["experience_letter"],
            "status": "in_progress",
            "requested_at": "2026-10-01T00:00:00+00:00",
            "created_at": "2026-10-01T00:00:00+00:00",
            "delivery_endpoint": None, "consent_requested_at": None,
            "consented_at": None, "started_at": None, "completed_at": None,
            "failure_code": None, "failure_detail": None, "idempotency_key": None,
        }

    db.store["transfers"] = [
        transfer(T_MUMBAI, ASHA, OLD_CO, NEW_CO),
        transfer(T_CHENNAI, BHAVNA, OLD_CO, NEW_CO),
        transfer(T_UNTAGGED, CHARU, OLD_CO, NEW_CO),
        # Inbound: OLD_CO receives. The employee here is one of NEW_CO's.
        transfer(T_INBOUND, ASHA, NEW_CO, OLD_CO),
    ]


def listed(service, location_id: str | None) -> set[str]:
    rows, _total = service.list_transfers(
        company_id=uuid.UUID(OLD_CO),
        location_id=uuid.UUID(location_id) if location_id else None,
    )
    return {r["id"] for r in rows}


# -----------------------------------------------------------------------------
# The list
# -----------------------------------------------------------------------------


def test_a_branch_member_sees_only_their_own_branchs_releases(service, db) -> None:
    assert listed(service, MUMBAI) == {T_MUMBAI, T_INBOUND}


def test_a_branch_member_does_not_see_another_branchs_release(service, db) -> None:
    """The whole point of the feature."""
    assert T_CHENNAI not in listed(service, MUMBAI)
    assert T_MUMBAI not in listed(service, CHENNAI)


def test_an_untagged_employees_transfer_is_hidden_from_branch_members(
    service, db
) -> None:
    """Null is "nobody has said yet", so no branch may assume it is theirs.

    It stays visible to owners and admins, who route it - which is what the
    untagged list in the employees router is for.
    """
    assert T_UNTAGGED not in listed(service, MUMBAI)
    assert T_UNTAGGED not in listed(service, CHENNAI)
    assert T_UNTAGGED in listed(service, None)


def test_the_receiving_direction_is_never_filtered(service, db) -> None:
    """The employee's branch describes the OTHER company's structure here.

    Filtering on it would hide a company's own incoming requests based on a
    fact about somebody else's org chart.
    """
    assert T_INBOUND in listed(service, MUMBAI)
    assert T_INBOUND in listed(service, CHENNAI)


def test_an_unrestricted_caller_sees_everything(service, db) -> None:
    assert listed(service, None) == {T_MUMBAI, T_CHENNAI, T_UNTAGGED, T_INBOUND}


def test_a_branch_with_no_tagged_employees_still_sees_inbound(service, db) -> None:
    """An empty IN list is not valid syntax to send, so this is the branch
    where the query is narrowed instead. Getting it wrong would either error
    or widen to everything."""
    empty = "77777777-0000-0000-0000-000000000009"
    db.store["company_locations"].append(
        {"id": empty, "company_id": OLD_CO, "name": "Pune", "code": None,
         "archived_at": None}
    )

    assert listed(service, empty) == {T_INBOUND}


def test_the_total_counts_only_what_the_branch_may_see(service, db) -> None:
    """A count that ignored the filter would tell a member how much work
    exists at branches they cannot see."""
    _rows, total = service.list_transfers(
        company_id=uuid.UUID(OLD_CO), location_id=uuid.UUID(MUMBAI)
    )

    assert total == 2


def test_another_companys_branch_id_grants_nothing(service, db) -> None:
    """Passing a branch id belonging to another company yields nothing.

    Note what actually stops this, because the first version of this docstring
    claimed the wrong thing: the employee lookup's source_company_id predicate
    is NOT the control. Removing it fails no test, because the transfer query
    still requires from_company_id to be this company, and an employees_ref
    row's source_company_id IS the releasing company - so a foreign employee's
    id can never match a transfer this company released.

    This pins the combined outcome, which is what callers actually depend on.
    """
    foreign = "77777777-0000-0000-0000-00000000000f"
    db.store["company_locations"].append(
        {"id": foreign, "company_id": NEW_CO, "name": "Their Branch",
         "code": None, "archived_at": None}
    )
    db.store["employees_ref"].append(
        {"id": "66666666-0000-0000-0000-00000000000f", "source_company_id": NEW_CO,
         "full_name": "Their Employee", "email": "x@mail.example",
         "employee_code": None, "employment_start": None, "employment_end": None,
         "location_id": foreign}
    )

    assert listed(service, foreign) == {T_INBOUND}


# -----------------------------------------------------------------------------
# The direct-id route - the half that gets missed
# -----------------------------------------------------------------------------


def get_one(service, transfer_id: str, location_id: str | None):
    return service.get_transfer(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(OLD_CO),
        location_id=uuid.UUID(location_id) if location_id else None,
    )


def test_a_branch_member_may_read_their_own_branchs_transfer(service, db) -> None:
    assert get_one(service, T_MUMBAI, MUMBAI)["id"] == T_MUMBAI


def test_a_branch_member_cannot_read_another_branchs_transfer_by_id(
    service, db
) -> None:
    """C-1's shape: the list filter is useless if the id route is open.

    NotFound and not Forbidden - a 403 would confirm that a transfer exists
    for an employee of a branch they are not allowed to see.
    """
    with pytest.raises(NotFoundError):
        get_one(service, T_CHENNAI, MUMBAI)


def test_a_branch_member_cannot_read_an_untagged_transfer_by_id(service, db) -> None:
    with pytest.raises(NotFoundError):
        get_one(service, T_UNTAGGED, MUMBAI)


def test_the_id_route_does_not_filter_the_receiving_direction(service, db) -> None:
    assert get_one(service, T_INBOUND, CHENNAI)["id"] == T_INBOUND


def test_an_unrestricted_caller_may_read_any_of_their_transfers(service, db) -> None:
    for tid in (T_MUMBAI, T_CHENNAI, T_UNTAGGED, T_INBOUND):
        assert get_one(service, tid, None)["id"] == tid
