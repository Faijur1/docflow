"""Branch routing at the route, and the admin surface that makes it usable.

Three things live only here.

**Who is restricted.** The service takes a location_id and filters on it; the
ROUTE decides whether to pass one. An API key, an owner, an admin, and a
person with no branch must all come through unrestricted - and each for a
different reason, so each is pinned separately.

**The identity must actually carry the branch.** load_company_user's
projection feeds AuthContext.location_id. While writing this, that projection
did not select location_id, so every caller read None and the filter silently
let every branch see every release. Nothing failed. There is a test for the
projection itself below, because no behavioural test can see the difference
between "not restricted" and "restriction disabled".

**The admin surface is owner/admin only for reading too.** A branch member who
could list every former employee and their branch would hold the cross-branch
view the filter denies, obtained from a different endpoint.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_auth_service, get_db_client
from app.main import app
from app.services.auth_service import AuthContext, AuthService
from app.services.user_service import UserService, scopes_for_role
from tests.test_transfer import NEW_CO, OLD_CO, StubClient

MUMBAI = "77777777-0000-0000-0000-000000000001"
CHENNAI = "77777777-0000-0000-0000-000000000002"
ARCHIVED = "77777777-0000-0000-0000-000000000003"

ASHA = "66666666-0000-0000-0000-000000000001"   # Mumbai
BHAVNA = "66666666-0000-0000-0000-000000000002"  # Chennai
CHARU = "66666666-0000-0000-0000-000000000003"   # untagged
THEIRS = "66666666-0000-0000-0000-00000000000f"  # NEW_CO's employee

T_MUMBAI = "33333333-0000-0000-0000-000000000001"
T_CHENNAI = "33333333-0000-0000-0000-000000000002"


def _person(role: str = "member", location: str | None = MUMBAI) -> AuthContext:
    return AuthContext(
        company_id=uuid.UUID(OLD_CO),
        company_name="Old Employer Pvt Ltd",
        company_status="verified",
        scopes=scopes_for_role(role),
        actor_type="company_user",
        actor_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        user_email="person@oldemployer.example",
        role=role,
        location_id=uuid.UUID(location) if location else None,
    )


def _key() -> AuthContext:
    """A key has no branch and no role."""
    return AuthContext(
        company_id=uuid.UUID(OLD_CO),
        company_name="Old Employer Pvt Ltd",
        company_status="verified",
        scopes=frozenset({"transfers:read", "transfers:write", "locations:manage"}),
        actor_type="api_client",
        actor_id=uuid.uuid4(),
        user_id=None,
        user_email=None,
        role=None,
        location_id=None,
    )


@pytest.fixture
def stub() -> StubClient:
    client = StubClient()
    client.store["companies"] = [
        {"id": OLD_CO, "legal_name": "Old Employer Pvt Ltd", "status": "verified",
         "verified_domain": "oldemployer.example", "hr_system_webhook_url": None},
        {"id": NEW_CO, "legal_name": "New Employer Pvt Ltd", "status": "verified",
         "verified_domain": "newemployer.example", "hr_system_webhook_url": None},
    ]
    client.store["company_locations"] = [
        {"id": MUMBAI, "company_id": OLD_CO, "name": "Mumbai", "code": None,
         "archived_at": None},
        {"id": CHENNAI, "company_id": OLD_CO, "name": "Chennai", "code": None,
         "archived_at": None},
        {"id": ARCHIVED, "company_id": OLD_CO, "name": "Surat", "code": None,
         "archived_at": "2026-01-01T00:00:00+00:00"},
    ]
    client.store["employees_ref"] = [
        {"id": ASHA, "source_company_id": OLD_CO, "full_name": "Asha Menon",
         "email": "asha@mail.example", "email_hash": "h1", "phone_hash": None,
         "employee_code": None, "employment_start": None, "employment_end": None,
         "location_id": MUMBAI},
        {"id": BHAVNA, "source_company_id": OLD_CO, "full_name": "Bhavna Rao",
         "email": "bhavna@mail.example", "email_hash": "h2", "phone_hash": None,
         "employee_code": None, "employment_start": None, "employment_end": None,
         "location_id": CHENNAI},
        {"id": CHARU, "source_company_id": OLD_CO, "full_name": "Charu Pillai",
         "email": "charu@mail.example", "email_hash": "h3", "phone_hash": None,
         "employee_code": None, "employment_start": None, "employment_end": None,
         "location_id": None},
        {"id": THEIRS, "source_company_id": NEW_CO, "full_name": "Their Person",
         "email": "t@mail.example", "email_hash": "h4", "phone_hash": None,
         "employee_code": None, "employment_start": None, "employment_end": None,
         "location_id": None},
    ]

    def transfer(tid: str, employee: str) -> dict:
        return {
            "id": tid, "from_company_id": OLD_CO, "to_company_id": NEW_CO,
            "employee_ref_id": employee,
            "requested_documents": ["experience_letter"],
            "status": "in_progress",
            "requested_at": "2026-10-01T00:00:00+00:00",
            "created_at": "2026-10-01T00:00:00+00:00",
            "delivery_endpoint": None, "consent_requested_at": None,
            "consented_at": None, "started_at": None, "completed_at": None,
            "failure_code": None, "failure_detail": None, "idempotency_key": None,
        }

    client.store["transfers"] = [
        transfer(T_MUMBAI, ASHA),
        transfer(T_CHENNAI, BHAVNA),
    ]
    return client


@pytest.fixture
def client(stub: StubClient):
    def factory(context: AuthContext) -> TestClient:
        app.dependency_overrides[get_auth_context] = lambda: context
        app.dependency_overrides[get_db_client] = lambda: stub
        app.dependency_overrides[get_auth_service] = lambda: AuthService(stub)
        return TestClient(app)

    yield factory
    app.dependency_overrides.clear()


def ids(response) -> set[str]:
    return {t["id"] for t in response.json()["transfers"]}


# -----------------------------------------------------------------------------
# Who the route restricts
# -----------------------------------------------------------------------------


def test_a_branch_member_is_restricted(client) -> None:
    response = client(_person(location=MUMBAI)).get("/api/v1/transfers")

    assert response.status_code == 200, response.text
    assert ids(response) == {T_MUMBAI}


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_owner_or_admin_bypasses(client, role: str) -> None:
    """By design: this is the escalation path, and the only way an untagged
    employee's transfer is seen by anyone at all."""
    response = client(_person(role=role, location=MUMBAI)).get("/api/v1/transfers")

    assert ids(response) == {T_MUMBAI, T_CHENNAI}


def test_an_api_key_bypasses(client) -> None:
    """A key has no branch. Filtering one would break every integration.

    This pins the outcome, not the mechanism: a key's context carries no
    location_id, so the "no branch set" rule already decides it and deleting
    the explicit actor_type arm fails nothing. Asserting on a key that somehow
    had a branch would be asserting on a state no code path can produce.
    """
    response = client(_key()).get("/api/v1/transfers")

    assert ids(response) == {T_MUMBAI, T_CHENNAI}


def test_a_person_with_no_branch_bypasses(client) -> None:
    """Every company that has not set up branches is in this state, so
    restricting here would empty their lists."""
    response = client(_person(location=None)).get("/api/v1/transfers")

    assert ids(response) == {T_MUMBAI, T_CHENNAI}


def test_the_direct_id_route_is_restricted_too(client) -> None:
    """C-1's shape. The list filter is worthless if this route is open."""
    response = client(_person(location=MUMBAI)).get(f"/api/v1/transfers/{T_CHENNAI}")

    assert response.status_code == 404, response.text


def test_the_direct_id_route_still_serves_your_own_branch(client) -> None:
    response = client(_person(location=MUMBAI)).get(f"/api/v1/transfers/{T_MUMBAI}")

    assert response.status_code == 200, response.text


# -----------------------------------------------------------------------------
# The identity has to carry the branch
# -----------------------------------------------------------------------------


def test_the_loaded_user_carries_their_branch(stub: StubClient) -> None:
    """The silent-bypass guard.

    This projection feeds AuthContext.location_id. It omitted location_id at
    first, so every caller read None and nothing was restricted - and no
    behavioural test could tell, because "unrestricted" is a legitimate state
    for three other reasons.
    """
    user_id = str(uuid.uuid4())
    stub.store["company_users"] = [
        {"id": user_id, "company_id": OLD_CO, "email": "p@oldemployer.example",
         "full_name": "P", "role": "member", "disabled_at": None,
         "sessions_valid_from": None, "location_id": MUMBAI}
    ]

    loaded = UserService(stub).load_company_user(uuid.UUID(user_id))

    assert loaded is not None
    assert loaded["location_id"] == MUMBAI


# -----------------------------------------------------------------------------
# The admin surface
# -----------------------------------------------------------------------------

EMPLOYEES = "/api/v1/employees"


def test_a_member_cannot_list_former_employees(client) -> None:
    """Reading is as sensitive as writing: this list IS the cross-branch view."""
    response = client(_person(role="member")).get(EMPLOYEES)

    assert response.status_code == 403, response.text


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_admin_lists_former_employees_with_their_branches(client, role: str) -> None:
    response = client(_person(role=role)).get(EMPLOYEES)

    assert response.status_code == 200, response.text
    by_id = {e["id"]: e for e in response.json()["employees"]}
    assert by_id[ASHA]["location_name"] == "Mumbai"
    assert by_id[CHARU]["location_id"] is None
    # Another company's employee is not this company's to route.
    assert THEIRS not in by_id


def test_the_untagged_filter_is_the_admins_work_queue(client) -> None:
    response = client(_person(role="admin")).get(EMPLOYEES, params={"untagged": "true"})

    assert response.status_code == 200, response.text
    assert [e["id"] for e in response.json()["employees"]] == [CHARU]


def test_the_list_returns_the_address_but_not_the_hashes(client) -> None:
    """This test used to assert the opposite, and was changed on purpose.

    The address was withheld as PII minimisation. But an admin routing
    somebody sees a name and, for one record in eight, an employee code -
    which cannot tell two people of the same name apart, while tagging the
    wrong one shows their documents to a branch that should not see them. It
    is their own former employee's address and they already hold it, so
    withholding it bought no privacy and cost correctness.

    What stays out: the blind-index hashes and the phone number. Routing has
    no use for any of them.

    TWO BARRIERS, EACH SUFFICIENT ON ITS OWN
    ----------------------------------------
    The narrow select() means the hashes are never read, and the service
    builds its response field by field so an unexpected column could not be
    serialised anyway. Removing EITHER one alone fails no test - which is the
    point of having both - and removing BOTH fails this one. That is worth
    stating precisely, because an earlier version of this docstring claimed
    the mapping alone was the control, and a sabotage showed it was not.
    """
    response = client(_person(role="admin")).get(EMPLOYEES)

    assert response.status_code == 200, response.text
    assert "asha@mail.example" in response.text
    assert "email_hash" not in response.text
    assert "phone_hash" not in response.text
    assert "h1" not in response.text


def test_the_address_never_reaches_the_audit_trail(client, stub) -> None:
    """Showing it to an admin is not the same as writing it down.

    The audit log is read by people who need to know a branch was set, not
    whose record it was - the entity id already identifies that for anyone
    entitled to look it up.
    """
    response = client(_person(role="admin")).put(
        f"{EMPLOYEES}/{ASHA}/location", json={"location_id": CHENNAI}
    )

    assert response.status_code == 200, response.text
    entries = [
        r for r in stub.store["audit_log"]
        if str(r["action"]).startswith("employee.location")
    ]
    assert entries, "the tagging was not audited at all"
    for entry in entries:
        assert "asha@mail.example" not in str(entry)
        assert "Asha" not in str(entry.get("metadata"))


def test_tagging_an_employee_routes_their_transfer(client, stub) -> None:
    """The point of the whole feature, end to end through the routes."""
    before = client(_person(location=CHENNAI)).get("/api/v1/transfers")
    assert T_MUMBAI not in ids(before)

    moved = client(_person(role="admin")).put(
        f"{EMPLOYEES}/{ASHA}/location", json={"location_id": CHENNAI}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["location_name"] == "Chennai"

    after = client(_person(location=CHENNAI)).get("/api/v1/transfers")
    assert T_MUMBAI in ids(after)


def test_clearing_a_tag_returns_the_employee_to_the_admin_queue(client) -> None:
    cleared = client(_person(role="admin")).put(
        f"{EMPLOYEES}/{ASHA}/location", json={"location_id": None}
    )

    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["location_id"] is None
    # Now invisible to the branch that could see it a moment ago.
    assert T_MUMBAI not in ids(client(_person(location=MUMBAI)).get("/api/v1/transfers"))


def test_a_member_cannot_tag_an_employee(client) -> None:
    response = client(_person(role="member")).put(
        f"{EMPLOYEES}/{ASHA}/location", json={"location_id": CHENNAI}
    )

    assert response.status_code == 403, response.text


def test_another_companys_employee_cannot_be_tagged(client) -> None:
    """404 either way, so an admin cannot discover whose former employee
    somebody is by probing ids."""
    response = client(_person(role="admin")).put(
        f"{EMPLOYEES}/{THEIRS}/location", json={"location_id": MUMBAI}
    )

    assert response.status_code == 404, response.text


def test_an_archived_branch_is_refused(client) -> None:
    """Tagging to a closed branch would route the request to a queue nobody
    reads."""
    response = client(_person(role="admin")).put(
        f"{EMPLOYEES}/{ASHA}/location", json={"location_id": ARCHIVED}
    )

    assert response.status_code == 409, response.text


def test_another_companys_branch_is_refused(client) -> None:
    """The composite foreign key in 0025 refuses this in the database too."""
    other = str(uuid.uuid4())
    response = client(_person(role="admin")).put(
        f"{EMPLOYEES}/{ASHA}/location", json={"location_id": other}
    )

    assert response.status_code == 409, response.text


def test_a_missing_field_is_refused_rather_than_clearing_the_tag(client) -> None:
    """location_id is required-but-nullable: an omitted field would otherwise
    silently unroute somebody."""
    response = client(_person(role="admin")).put(f"{EMPLOYEES}/{ASHA}/location", json={})

    assert response.status_code == 422, response.text
