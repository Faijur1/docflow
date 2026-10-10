"""Who may change the shape of a company.

The service tests cover what a branch is. This covers the thing only an
endpoint can get wrong: whether `locations:manage` is actually enforced.

That distinction is not academic here. C-1 was a verification gate that was
defined, reviewed, and applied to no endpoint at all - it looked enforced in
the code that declared it and was not enforced anywhere it mattered. A scope
that exists and is never required is the same defect, so each write route is
exercised by a role that should be refused.

Why it matters for this scope in particular: an HR reassigning themselves to
another branch would be reassigning which employees' documents they can see.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_auth_service, get_db_client
from app.main import app
from app.services.auth_service import AuthContext, AuthService
from app.services.user_service import scopes_for_role
from tests.test_transfer import NEW_CO, StubClient


def _context(role: str = "owner", status: str = "verified") -> AuthContext:
    return AuthContext(
        company_id=uuid.UUID(NEW_CO),
        company_name="New Co",
        company_status=status,
        # Derived from the role, exactly as a session is: a test that hand-wrote
        # the scope set could pass while the real mapping withheld it.
        scopes=scopes_for_role(role),
        actor_type="company_user",
        actor_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        user_email="person@example.com",
        role=role,
    )


@pytest.fixture
def stub() -> StubClient:
    client = StubClient()
    client.store["companies"].append(
        {"id": NEW_CO, "legal_name": "New Co", "status": "verified"}
    )
    return client


@pytest.fixture
def client(stub: StubClient):
    def factory(role: str = "owner", status: str = "verified") -> TestClient:
        app.dependency_overrides[get_auth_context] = lambda: _context(role, status)
        app.dependency_overrides[get_db_client] = lambda: stub
        app.dependency_overrides[get_auth_service] = lambda: AuthService(stub)
        return TestClient(app)

    yield factory
    app.dependency_overrides.clear()


BRANCHES = "/api/v1/companies/locations"


# -----------------------------------------------------------------------------
# Who may write
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_admin_may_add_a_branch(client, role: str) -> None:
    response = client(role).post(BRANCHES, json={"name": "Mumbai"})

    assert response.status_code == 201, response.text
    assert response.json()["name"] == "Mumbai"


def test_a_member_may_not_add_a_branch(client) -> None:
    """The HR role. Changing the branch list changes who sees whose documents."""
    response = client("member").post(BRANCHES, json={"name": "Mumbai"})

    assert response.status_code == 403


def test_a_member_may_not_rename_a_branch(client) -> None:
    created = client("owner").post(BRANCHES, json={"name": "Mumbai"}).json()

    response = client("member").patch(
        f"{BRANCHES}/{created['id']}", json={"name": "Somewhere Else"}
    )

    assert response.status_code == 403


def test_a_member_may_not_archive_a_branch(client) -> None:
    created = client("owner").post(BRANCHES, json={"name": "Mumbai"}).json()

    response = client("member").patch(
        f"{BRANCHES}/{created['id']}", json={"archived": True}
    )

    assert response.status_code == 403


def test_the_scope_is_absent_from_the_member_role(client) -> None:
    """Asserted directly, so the mapping cannot drift from the routes.

    If `member` ever gained locations:manage, every test above would still
    pass while the intent was gone.
    """
    assert "locations:manage" not in scopes_for_role("member")
    assert "locations:manage" in scopes_for_role("admin")
    assert "locations:manage" in scopes_for_role("owner")


# -----------------------------------------------------------------------------
# Who may read
# -----------------------------------------------------------------------------


def test_a_member_may_read_the_branch_list(client) -> None:
    """They need it: every screen naming a branch has to resolve the name."""
    client("owner").post(BRANCHES, json={"name": "Mumbai"})

    response = client("member").get(BRANCHES)

    assert response.status_code == 200
    assert [b["name"] for b in response.json()["locations"]] == ["Mumbai"]


def test_archived_branches_are_excluded_unless_asked_for(client) -> None:
    created = client("owner").post(BRANCHES, json={"name": "Mumbai"}).json()
    client("owner").patch(f"{BRANCHES}/{created['id']}", json={"archived": True})

    api = client("owner")
    assert api.get(BRANCHES).json()["total"] == 0
    assert api.get(f"{BRANCHES}?include_archived=true").json()["total"] == 1


# -----------------------------------------------------------------------------
# The verification gate
# -----------------------------------------------------------------------------


def test_an_unverified_company_cannot_manage_branches(client) -> None:
    """C-1's gate, on new routes.

    An unverified company may sign in and be told it is waiting. It may not
    start building out an organisation on a platform that has not accepted it.
    """
    api = client("owner", status="pending_verification")

    assert api.post(BRANCHES, json={"name": "Mumbai"}).status_code == 403
    assert api.get(BRANCHES).status_code == 403


# -----------------------------------------------------------------------------
# Errors a caller has to be able to act on
# -----------------------------------------------------------------------------


def test_a_duplicate_name_is_a_conflict_not_a_server_error(client) -> None:
    api = client("owner")
    api.post(BRANCHES, json={"name": "Mumbai"})

    response = api.post(BRANCHES, json={"name": "mumbai"})

    assert response.status_code == 409
    assert "already exists" in response.json()["error"]["message"]


def test_a_blank_name_is_refused_with_a_usable_message(client) -> None:
    response = client("owner").post(BRANCHES, json={"name": "   "})

    assert response.status_code == 422


def test_an_unknown_branch_is_a_404(client) -> None:
    response = client("owner").patch(
        f"{BRANCHES}/{uuid.uuid4()}", json={"name": "Nowhere"}
    )

    assert response.status_code == 404


# -----------------------------------------------------------------------------
# What the audit trail says about WHO acted
# -----------------------------------------------------------------------------


def _key_context(status: str = "verified") -> AuthContext:
    """An API key granted locations:manage.

    The scope is outside DEFAULT_SCOPES but can be granted explicitly, so this
    is a real caller rather than a hypothetical one.
    """
    return AuthContext(
        company_id=uuid.UUID(NEW_CO),
        company_name="New Co",
        company_status=status,
        scopes=frozenset({"transfers:read", "locations:manage"}),
        actor_type="api_client",
        actor_id=uuid.uuid4(),
        # A key has no person behind it.
        user_id=None,
        user_email=None,
        role=None,
    )


def test_a_key_is_recorded_as_a_key_not_a_person(client, stub) -> None:
    """The audit trail must not claim a human did this.

    The actor used to be inferred with `"company_user" if actor_id else
    "api_client"` - but both credential paths always set actor_id (a key id or
    a user id), so the test was always true and every key-driven change was
    recorded as a person, with actor_id pointing at an API key. AuditService
    never raises, so nothing objected.
    """
    # Build through the fixture so the database and auth-service overrides are
    # in place, then swap only the credential. A bare TestClient(app) would
    # reach for the real Supabase.
    http = client("owner")
    app.dependency_overrides[get_auth_context] = _key_context
    response = http.post(BRANCHES, json={"name": "Pune"})

    assert response.status_code == 201, response.text
    entries = [r for r in stub.store["audit_log"] if r["action"] == "location.created"]
    assert entries, "the create was not audited at all"
    assert entries[-1]["actor_type"] == "api_client"


def test_a_session_is_still_recorded_as_a_person(client, stub) -> None:
    client("owner").post(BRANCHES, json={"name": "Nagpur"})

    entries = [r for r in stub.store["audit_log"] if r["action"] == "location.created"]
    assert entries[-1]["actor_type"] == "company_user"
