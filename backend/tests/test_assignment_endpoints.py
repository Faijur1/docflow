"""What only an endpoint can get wrong about the claim queue.

The service tests cover what a claim is. Two things live only at the route:

**An API key reaching the claim route.** The service refuses a claim with no
user id, but it is the route that decides what to pass. If it ever passed
`context.actor_id` instead of `context.user_id`, every key would claim
successfully under a user id that is really a key id - and the service tests
would still pass, because they call the service directly.

**The counterparty's transfer response.** The isolation is enforced by the
service's company_id argument, but it is the route that supplies it. A route
that resolved the assignment without scoping would publish the other side's
staffing on an endpoint both parties read.

C-1 is the precedent: a verification gate that was defined, reviewed, and
applied to no endpoint at all.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_auth_service, get_db_client
from app.main import app
from app.services.auth_service import AuthContext, AuthService
from app.services.user_service import scopes_for_role
from tests.test_transfer import NEW_CO, OLD_CO, StubClient

TRANSFER = "33333333-3333-3333-3333-333333333333"
PRIYA = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
RAVI = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000002")
SABITA = uuid.UUID("cccccccc-0000-0000-0000-000000000001")


def _session(
    *,
    company: str = NEW_CO,
    user: uuid.UUID = PRIYA,
    role: str = "member",
    status: str = "verified",
) -> AuthContext:
    return AuthContext(
        company_id=uuid.UUID(company),
        company_name="A Company",
        company_status=status,
        # Derived from the role, as a real session is.
        scopes=scopes_for_role(role),
        actor_type="company_user",
        actor_id=user,
        user_id=user,
        user_email="person@example.com",
        role=role,
    )


def _api_key(*, company: str = NEW_CO, status: str = "verified") -> AuthContext:
    """What an API-key request actually carries: no user, no role."""
    return AuthContext(
        company_id=uuid.UUID(company),
        company_name="A Company",
        company_status=status,
        scopes=frozenset(
            {"transfers:read", "transfers:write", "consents:read", "consents:write"}
        ),
        actor_type="api_client",
        actor_id=uuid.uuid4(),
        user_id=None,
        user_email=None,
        role=None,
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
    client.store["transfers"] = [
        {
            "id": TRANSFER,
            "from_company_id": OLD_CO,
            "to_company_id": NEW_CO,
            "status": "in_progress",
            "requested_documents": ["experience_letter"],
            "requested_at": "2026-10-01T00:00:00+00:00",
            "employee_ref_id": "44444444-4444-4444-4444-444444444444",
            "delivery_endpoint": None,
            "consent_requested_at": None,
            "consented_at": None,
            "started_at": None,
            "completed_at": None,
            "failure_code": None,
            "failure_detail": None,
            "idempotency_key": None,
        }
    ]
    client.store["employees_ref"] = [
        {"id": "44444444-4444-4444-4444-444444444444", "company_id": NEW_CO,
         "full_name": "Asha Menon", "employee_code": None,
         "employment_start": None, "employment_end": None}
    ]
    client.store["company_users"] = [
        {"id": str(PRIYA), "company_id": NEW_CO, "email": "priya@newemployer.example",
         "full_name": "Priya Nair", "role": "member", "disabled_at": None},
        {"id": str(RAVI), "company_id": NEW_CO, "email": "ravi@newemployer.example",
         "full_name": "Ravi Kumar", "role": "member", "disabled_at": None},
        {"id": str(SABITA), "company_id": OLD_CO, "email": "hr@oldemployer.example",
         "full_name": "Sabita Das", "role": "owner", "disabled_at": None},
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


CLAIM = f"/api/v1/transfers/{TRANSFER}/claim"
RELEASE = f"/api/v1/transfers/{TRANSFER}/release"
REASSIGN = f"/api/v1/transfers/{TRANSFER}/reassign"
DETAIL = f"/api/v1/transfers/{TRANSFER}"


# -----------------------------------------------------------------------------
# The route must pass the person, not the credential
# -----------------------------------------------------------------------------


def test_an_api_key_is_refused_at_the_route(client, stub) -> None:
    """The failure this test exists for: passing actor_id in place of user_id.

    That would succeed, and record a key id in a column that means "person".
    """
    response = client(_api_key()).post(CLAIM, json={})

    assert response.status_code == 409, response.text
    assert "signed-in user" in response.json()["error"]["message"]
    assert stub.store.get("transfer_assignments", []) == []


def test_a_signed_in_person_may_claim(client) -> None:
    response = client(_session()).post(CLAIM, json={})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["claimed_by"] == str(PRIYA)
    assert body["claimed_by_name"] == "Priya Nair"


# -----------------------------------------------------------------------------
# The counterparty's view
# -----------------------------------------------------------------------------


def test_the_holder_sees_the_assignment_on_the_transfer(client) -> None:
    session = _session()
    client(session).post(CLAIM, json={})

    response = client(session).get(DETAIL)

    assert response.status_code == 200, response.text
    assert response.json()["assignment"]["claimed_by_name"] == "Priya Nair"


def test_the_counterparty_sees_no_assignment_on_the_same_transfer(client) -> None:
    """Both companies read this endpoint for the same transfer.

    The releasing company must see null - not a redacted object, and
    certainly not a name.
    """
    client(_session(company=NEW_CO, user=PRIYA)).post(CLAIM, json={})

    response = client(
        _session(company=OLD_CO, user=SABITA, role="owner")
    ).get(DETAIL)

    assert response.status_code == 200, response.text
    assert response.json()["assignment"] is None
    assert "Priya" not in response.text


def test_the_counterparty_sees_no_assignment_in_the_list(client) -> None:
    client(_session(company=NEW_CO, user=PRIYA)).post(CLAIM, json={})

    response = client(_session(company=OLD_CO, user=SABITA, role="owner")).get(
        "/api/v1/transfers"
    )

    assert response.status_code == 200, response.text
    assert [t["assignment"] for t in response.json()["transfers"]] == [None]
    assert "Priya" not in response.text


# -----------------------------------------------------------------------------
# Who may reassign
# -----------------------------------------------------------------------------


def test_a_member_may_not_reassign(client) -> None:
    client(_session(user=PRIYA)).post(CLAIM, json={})

    response = client(_session(user=RAVI, role="member")).post(
        REASSIGN, json={"to_user_id": str(RAVI)}
    )

    assert response.status_code == 403, response.text


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_admin_may_reassign(client, role: str) -> None:
    client(_session(user=PRIYA)).post(CLAIM, json={})

    response = client(_session(user=RAVI, role=role)).post(
        REASSIGN, json={"to_user_id": str(RAVI)}
    )

    assert response.status_code == 200, response.text
    assert response.json()["claimed_by"] == str(RAVI)


def test_a_member_may_release_their_own_claim(client) -> None:
    session = _session(user=PRIYA)
    client(session).post(CLAIM, json={})

    response = client(session).post(RELEASE, json={})

    assert response.status_code == 200, response.text
    assert response.json()["released_at"] is not None


# -----------------------------------------------------------------------------
# The gates every other transfer route has
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("path", [CLAIM, RELEASE, REASSIGN])
def test_an_unverified_company_is_refused(client, path: str) -> None:
    """C-1 was exactly this gate missing from routes that declared it."""
    response = client(_session(status="pending_verification")).post(
        path, json={"to_user_id": str(RAVI)}
    )

    assert response.status_code == 403, response.text


def test_an_unknown_field_is_refused_rather_than_ignored(client) -> None:
    """extra="forbid" on the request, so a caller is told, not silently
    ignored - being ignored would leave them believing it took effect."""
    response = client(_session(role="admin")).post(
        REASSIGN, json={"to_user_id": str(RAVI), "company_id": str(OLD_CO)}
    )

    assert response.status_code == 422, response.text
