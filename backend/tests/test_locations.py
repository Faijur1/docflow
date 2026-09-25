"""A company's branches.

Two properties carry the weight here.

**Names are unique per company, case-insensitively.** Routing matches an HR's
branch to an employee's branch, so "Mumbai" and "mumbai" existing side by side
would mean two branches nobody can tell apart and requests reaching whichever
the employee happened to be tagged with. The failure would be silent.

**Branches are archived, never deleted.** company_users and employees_ref will
reference these rows, and those references explain how a past transfer was
handled. Deleting one breaks the explanation a year later.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.exceptions import NotFoundError
from app.services.audit_service import AuditService
from app.services.location_service import (
    DuplicateLocationError,
    LocationLimitError,
    LocationService,
)
from tests.test_transfer import ACTOR, NEW_CO, OLD_CO, StubClient, db  # noqa: F401


@pytest.fixture
def service(db: StubClient) -> LocationService:
    return LocationService(db, AuditService(db))


def make(service: LocationService, name: str, code: str | None = None,
         company: str = NEW_CO) -> dict:
    return service.create_location(
        company_id=uuid.UUID(company), name=name, code=code, actor_id=ACTOR
    )


# -----------------------------------------------------------------------------
# Creating
# -----------------------------------------------------------------------------


def test_a_branch_is_created_and_listed(service) -> None:
    created = make(service, "Mumbai")

    rows = service.list_locations(company_id=uuid.UUID(NEW_CO))

    assert [r["name"] for r in rows] == ["Mumbai"]
    assert created["name"] == "Mumbai"


def test_names_are_trimmed(service) -> None:
    created = make(service, "  Pune  ")

    assert created["name"] == "Pune"


def test_a_blank_code_is_stored_as_absent(service) -> None:
    """Empty string and "no code" must not be two different states.

    Otherwise a uniqueness check on codes treats several branches with "" as
    colliding, and the operator has no idea why.
    """
    created = make(service, "Chennai", code="   ")

    assert created["code"] is None


def test_branches_are_listed_in_name_order(service) -> None:
    for name in ("Pune", "Mumbai", "Chennai"):
        make(service, name)

    rows = service.list_locations(company_id=uuid.UUID(NEW_CO))

    assert [r["name"] for r in rows] == ["Chennai", "Mumbai", "Pune"]


# -----------------------------------------------------------------------------
# One name per company
# -----------------------------------------------------------------------------


def test_the_same_name_twice_is_refused(service) -> None:
    make(service, "Mumbai")

    with pytest.raises(DuplicateLocationError):
        make(service, "Mumbai")


def test_a_name_differing_only_in_case_is_refused(service) -> None:
    """The property routing depends on.

    Two branches a person reads as identical would route by whichever row an
    employee happened to be tagged with, and nothing would report it.
    """
    make(service, "Mumbai")

    with pytest.raises(DuplicateLocationError):
        make(service, "mumbai")

    with pytest.raises(DuplicateLocationError):
        make(service, "MUMBAI")


def test_a_duplicate_code_is_refused(service) -> None:
    make(service, "Mumbai", code="BOM")

    with pytest.raises(DuplicateLocationError):
        make(service, "Navi Mumbai", code="bom")


def test_another_company_may_use_the_same_name(service) -> None:
    """Uniqueness is per company. Two employers both have a Mumbai office."""
    make(service, "Mumbai", company=NEW_CO)
    other = make(service, "Mumbai", company=OLD_CO)

    assert other["name"] == "Mumbai"
    assert len(service.list_locations(company_id=uuid.UUID(NEW_CO))) == 1
    assert len(service.list_locations(company_id=uuid.UUID(OLD_CO))) == 1


def test_renaming_onto_an_existing_name_is_refused(service) -> None:
    make(service, "Mumbai")
    pune = make(service, "Pune")

    with pytest.raises(DuplicateLocationError):
        service.update_location(
            location_id=uuid.UUID(pune["id"]),
            company_id=uuid.UUID(NEW_CO),
            name="mumbai",
            actor_id=ACTOR,
        )


# -----------------------------------------------------------------------------
# Archiving, never deleting
# -----------------------------------------------------------------------------


def test_archiving_hides_a_branch_without_removing_it(service, db) -> None:
    branch = make(service, "Mumbai")

    service.update_location(
        location_id=uuid.UUID(branch["id"]),
        company_id=uuid.UUID(NEW_CO),
        archived=True,
        actor_id=ACTOR,
    )

    assert service.list_locations(company_id=uuid.UUID(NEW_CO)) == []
    with_archived = service.list_locations(
        company_id=uuid.UUID(NEW_CO), include_archived=True
    )
    assert len(with_archived) == 1
    assert with_archived[0]["archived_at"] is not None
    # Still a row: references from users and employees must keep resolving.
    assert len(db.store["company_locations"]) == 1


def test_an_archived_branch_can_be_restored(service) -> None:
    branch = make(service, "Mumbai")
    for archived in (True, False):
        service.update_location(
            location_id=uuid.UUID(branch["id"]),
            company_id=uuid.UUID(NEW_CO),
            archived=archived,
            actor_id=ACTOR,
        )

    rows = service.list_locations(company_id=uuid.UUID(NEW_CO))
    assert len(rows) == 1
    assert rows[0]["archived_at"] is None


def test_an_archived_name_is_still_taken(service) -> None:
    """Reusing a retired branch's name makes the audit trail ambiguous.

    A transfer handled by "Mumbai" in 2024 and another by a different "Mumbai"
    in 2026 would be indistinguishable.
    """
    branch = make(service, "Mumbai")
    service.update_location(
        location_id=uuid.UUID(branch["id"]),
        company_id=uuid.UUID(NEW_CO),
        archived=True,
        actor_id=ACTOR,
    )

    with pytest.raises(DuplicateLocationError):
        make(service, "Mumbai")


# -----------------------------------------------------------------------------
# Scoping
# -----------------------------------------------------------------------------


def test_another_companys_branch_is_reported_missing(service) -> None:
    """404 rather than 403: a refusal confirming it exists discloses the
    structure of a company the caller has no relationship with."""
    branch = make(service, "Mumbai", company=OLD_CO)

    with pytest.raises(NotFoundError):
        service.get_location(
            location_id=uuid.UUID(branch["id"]), company_id=uuid.UUID(NEW_CO)
        )


def test_another_companys_branch_cannot_be_updated(service, db) -> None:
    """Ownership is checked before anything is written.

    Without the check the update would match no rows and report success over a
    no-op, which reads as "renamed" to the caller.
    """
    branch = make(service, "Mumbai", company=OLD_CO)

    with pytest.raises(NotFoundError):
        service.update_location(
            location_id=uuid.UUID(branch["id"]),
            company_id=uuid.UUID(NEW_CO),
            name="Hijacked",
            actor_id=ACTOR,
        )

    assert db.store["company_locations"][0]["name"] == "Mumbai"


def test_listing_never_returns_another_companys_branches(service) -> None:
    make(service, "Mumbai", company=NEW_CO)
    make(service, "Delhi", company=OLD_CO)

    rows = service.list_locations(company_id=uuid.UUID(NEW_CO))

    assert [r["name"] for r in rows] == ["Mumbai"]


# -----------------------------------------------------------------------------
# The limit
# -----------------------------------------------------------------------------


def test_the_branch_limit_is_enforced(service, monkeypatch) -> None:
    """Nothing else bounds this, and branches cannot be deleted.

    A loop that created rows without a cap would leave every picker in the
    product unusable with no way to undo it.
    """
    from app.services import location_service

    monkeypatch.setattr(
        location_service.settings, "MAX_LOCATIONS_PER_COMPANY", 2, raising=False
    )

    make(service, "One")
    make(service, "Two")

    with pytest.raises(LocationLimitError):
        make(service, "Three")


def test_archived_branches_count_towards_the_limit(service, monkeypatch) -> None:
    """They still hold a name, so they still occupy a slot."""
    from app.services import location_service

    monkeypatch.setattr(
        location_service.settings, "MAX_LOCATIONS_PER_COMPANY", 1, raising=False
    )

    branch = make(service, "One")
    service.update_location(
        location_id=uuid.UUID(branch["id"]),
        company_id=uuid.UUID(NEW_CO),
        archived=True,
        actor_id=ACTOR,
    )

    with pytest.raises(LocationLimitError):
        make(service, "Two")


# -----------------------------------------------------------------------------
# Audit
# -----------------------------------------------------------------------------


def test_branch_changes_are_audited(service, db) -> None:
    branch = make(service, "Mumbai")
    service.update_location(
        location_id=uuid.UUID(branch["id"]),
        company_id=uuid.UUID(NEW_CO),
        archived=True,
        actor_id=ACTOR,
    )

    actions = [r["action"] for r in db.store["audit_log"]]
    assert "location.created" in actions
    assert "location.archived" in actions


def test_an_empty_update_changes_nothing(service, db) -> None:
    """A PATCH with no fields is a no-op, not an audit entry claiming a change."""
    branch = make(service, "Mumbai")
    before = len(db.store["audit_log"])

    result = service.update_location(
        location_id=uuid.UUID(branch["id"]),
        company_id=uuid.UUID(NEW_CO),
        actor_id=ACTOR,
    )

    assert result["name"] == "Mumbai"
    assert len(db.store["audit_log"]) == before
