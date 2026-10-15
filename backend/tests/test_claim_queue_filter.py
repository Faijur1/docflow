"""Filtering the transfer list by who is handling each request.

WHY THIS IS IN THE QUERY AND NOT IN PYTHON
------------------------------------------
Filtering a fetched page would narrow what the reader sees while leaving
`total` describing the unfiltered set - so the pager would offer pages that do
not exist, and "3 unclaimed" would sit above a list of eleven. The same reason
the tenant and branch predicates are in the query.

THE TWO EMPTY CASES POINT IN OPPOSITE DIRECTIONS
------------------------------------------------
With nothing claimed at all, every transfer is unclaimed - the answer is the
whole list. With nothing claimed BY ME, "mine" is empty - the answer is no
rows. Same absence of data, opposite correct answers, which is exactly the
kind of pair a single `if not ids` branch gets backwards and shows a company
its entire list under a heading promising otherwise.

Both are sent to PostgREST as they are: in.() matches nothing and not.in.()
excludes nothing. That was checked against the database rather than assumed -
an earlier version of this file asserted both were syntax errors and worked
around one with a sentinel uuid.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.exceptions import NotFoundError
from app.services.audit_service import AuditService
from app.services.connectors import NullConnector
from app.services.transfer_service import (
    AssignedFilterNeedsAPersonError,
    TransferService,
)
from tests.test_transfer import NEW_CO, OLD_CO, OTHER_CO, StubClient, db  # noqa: F401

ME = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
COLLEAGUE = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000002")
STRANGER = uuid.UUID("bbbbbbbb-0000-0000-0000-000000000001")

T_MINE = "33333333-0000-0000-0000-000000000001"
T_THEIRS = "33333333-0000-0000-0000-000000000002"
T_FREE = "33333333-0000-0000-0000-000000000003"
T_RELEASED = "33333333-0000-0000-0000-000000000004"


@pytest.fixture
def service(db: StubClient) -> TransferService:
    return TransferService(db, AuditService(db), NullConnector())


@pytest.fixture(autouse=True)
def seed(db: StubClient) -> None:
    def transfer(tid: str) -> dict:
        return {
            "id": tid, "from_company_id": OLD_CO, "to_company_id": NEW_CO,
            "employee_ref_id": "66666666-0000-0000-0000-000000000001",
            "requested_documents": ["experience_letter"],
            "status": "in_progress",
            "requested_at": "2026-10-01T00:00:00+00:00",
            "created_at": "2026-10-01T00:00:00+00:00",
            "delivery_endpoint": None, "consent_requested_at": None,
            "consented_at": None, "started_at": None, "completed_at": None,
            "failure_code": None, "failure_detail": None, "idempotency_key": None,
        }

    db.store["transfers"] = [
        transfer(T_MINE), transfer(T_THEIRS), transfer(T_FREE),
        transfer(T_RELEASED),
    ]
    db.store["employees_ref"] = [
        {"id": "66666666-0000-0000-0000-000000000001", "source_company_id": OLD_CO,
         "full_name": "Asha Menon", "email": "asha@mail.example",
         "employee_code": None, "employment_start": None, "employment_end": None,
         "location_id": None}
    ]

    def claim(tid: str, by: uuid.UUID, company: str, released: str | None) -> dict:
        return {
            "id": str(uuid.uuid4()), "transfer_id": tid, "company_id": company,
            "claimed_by": str(by), "claimed_at": "2026-10-10T00:00:00+00:00",
            "released_at": released, "released_by": None,
            "release_reason": None,
            "created_at": "2026-10-10T00:00:00+00:00",
        }

    db.store["transfer_assignments"] = [
        claim(T_MINE, ME, NEW_CO, None),
        claim(T_THEIRS, COLLEAGUE, NEW_CO, None),
        # Handed back, so the transfer is unclaimed again.
        claim(T_RELEASED, ME, NEW_CO, "2026-10-11T00:00:00+00:00"),
        # Another company's claim on one of the same transfers. It says
        # nothing about what is free for us.
        claim(T_FREE, STRANGER, OTHER_CO, None),
    ]


def listed(service, **kwargs) -> set[str]:
    rows, _total = service.list_transfers(
        company_id=uuid.UUID(NEW_CO), **kwargs
    )
    return {r["id"] for r in rows}


def total_for(service, **kwargs) -> int:
    _rows, total = service.list_transfers(company_id=uuid.UUID(NEW_CO), **kwargs)
    return total


# -----------------------------------------------------------------------------
# What each filter returns
# -----------------------------------------------------------------------------


def test_no_filter_returns_everything(service, db) -> None:
    assert listed(service) == {T_MINE, T_THEIRS, T_FREE, T_RELEASED}


def test_mine_returns_only_what_i_hold(service, db) -> None:
    assert listed(service, assigned="mine", acting_user_id=ME) == {T_MINE}


def test_unclaimed_excludes_what_anyone_here_holds(service, db) -> None:
    """Including a colleague's. An unclaimed queue is work nobody has taken,
    not work I have not taken."""
    assert listed(service, assigned="unclaimed") == {T_FREE, T_RELEASED}


def test_a_released_claim_makes_the_transfer_free_again(service, db) -> None:
    """Released rows are history. A handed-back request is waiting again."""
    free = listed(service, assigned="unclaimed")

    assert T_RELEASED in free
    assert T_RELEASED not in listed(service, assigned="mine", acting_user_id=ME)


def test_another_companys_claim_does_not_hide_our_transfer(service, db) -> None:
    """Both parties claim independently, and neither sees the other's claim.

    T_FREE is held by the releasing company. For us it is unclaimed, and a
    filter that ignored company_id would hide it from our own queue.
    """
    assert T_FREE in listed(service, assigned="unclaimed")


def test_the_total_describes_the_filtered_set(service, db) -> None:
    """Otherwise the pager offers pages that do not exist, and the count above
    the list contradicts the list."""
    assert total_for(service, assigned="mine", acting_user_id=ME) == 1
    assert total_for(service, assigned="unclaimed") == 2
    assert total_for(service) == 4


def test_the_filters_combine_with_status(service, db) -> None:
    db.store["transfers"][0]["status"] = "completed"

    assert listed(service, assigned="mine", acting_user_id=ME,
                  status="in_progress") == set()
    assert listed(service, assigned="mine", acting_user_id=ME,
                  status="completed") == {T_MINE}


# -----------------------------------------------------------------------------
# The two empty cases
# -----------------------------------------------------------------------------


def test_with_nothing_claimed_everything_is_unclaimed(service, db) -> None:
    """The whole list, not none of it."""
    db.store["transfer_assignments"] = []

    assert listed(service, assigned="unclaimed") == {
        T_MINE, T_THEIRS, T_FREE, T_RELEASED
    }


def test_holding_nothing_means_mine_is_empty(service, db) -> None:
    """The opposite answer from the same absence of data: no rows, not all of
    them."""
    db.store["transfer_assignments"] = []

    assert listed(service, assigned="mine", acting_user_id=ME) == set()
    assert total_for(service, assigned="mine", acting_user_id=ME) == 0


def test_mine_is_empty_when_only_colleagues_hold_things(service, db) -> None:
    assert listed(service, assigned="mine", acting_user_id=COLLEAGUE) == {T_THEIRS}
    assert listed(service, assigned="mine", acting_user_id=STRANGER) == set()


# -----------------------------------------------------------------------------
# Who may ask
# -----------------------------------------------------------------------------


def test_an_api_key_cannot_ask_for_mine(service, db) -> None:
    """There is nobody to mean.

    Refused rather than answered with an empty list, because empty would read
    as "you hold nothing" when the question does not apply.
    """
    with pytest.raises(AssignedFilterNeedsAPersonError):
        listed(service, assigned="mine", acting_user_id=None)


def test_an_api_key_may_still_ask_for_unclaimed(service, db) -> None:
    """That question is about the company, not about a person."""
    assert listed(service, assigned="unclaimed", acting_user_id=None) == {
        T_FREE, T_RELEASED
    }


# -----------------------------------------------------------------------------
# Defence in depth
# -----------------------------------------------------------------------------


def test_a_widened_mine_filter_is_refused_not_served(service, db, monkeypatch) -> None:
    """If the query ever stopped narrowing, this must fail loudly.

    A silent widening here shows one person another person's work, which looks
    entirely ordinary on screen.
    """
    monkeypatch.setattr(
        TransferService, "_claimed_transfer_ids",
        lambda self, company_id, only_user=None: [T_MINE],
    )
    # Make the stub ignore the IN predicate, as a broken query builder would.
    original = type(db.table("transfers"))._matches
    monkeypatch.setattr(
        type(db.table("transfers")), "_matches",
        lambda self, row: original(self, row) or True,
    )

    with pytest.raises(NotFoundError):
        listed(service, assigned="mine", acting_user_id=ME)
