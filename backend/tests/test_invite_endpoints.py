"""Who may invite, and who may accept.

The service tests cover what an invitation does. This covers what only an
endpoint can get wrong.

WHY THIS FILE EXISTS AT ALL
---------------------------
C-1 was a verification gate that was written, reviewed and applied to no
endpoint. It read as enforced in the place that declared it and enforced
nothing anywhere it mattered, and it took a deliberate probe to find.

`users:manage` is the same kind of thing: a scope that grants the ability to
create accounts inside a company. If the route did not require it, every test
about roles would still pass while any member could invite themselves an
admin. So each write is exercised by a role that must be refused.

The acceptance routes are the opposite case - they are deliberately
unauthenticated, because the person using them has no account yet. That needs
asserting too, or a later change adding a session requirement would lock out
exactly the people the flow is for.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_auth_service, get_db_client
from app.main import app
from app.services.auth_service import AuthContext, AuthService
from app.services.notifications import get_notification_sender
from app.services.user_service import scopes_for_role
from tests.test_consent import CapturingNotifier
from tests.test_transfer import NEW_CO, StubClient

PASSWORD = "A-Perfectly-Fine-Password-42"
INVITES = "/api/v1/auth/invites"


def _context(role: str = "owner", status: str = "verified") -> AuthContext:
    return AuthContext(
        company_id=uuid.UUID(NEW_CO),
        company_name="New Co",
        company_status=status,
        # From the real mapping, not a hand-written set: a test that invented
        # its own scopes could pass while the mapping withheld them.
        scopes=scopes_for_role(role),
        actor_type="company_user",
        actor_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        user_email="boss@example.com",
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
def notifier() -> CapturingNotifier:
    return CapturingNotifier()


@pytest.fixture
def client(stub: StubClient, notifier: CapturingNotifier):
    """Two flavours: authenticated (to invite) and anonymous (to accept)."""

    def factory(role: str | None = "owner", status: str = "verified") -> TestClient:
        app.dependency_overrides[get_db_client] = lambda: stub
        app.dependency_overrides[get_auth_service] = lambda: AuthService(stub)
        app.dependency_overrides[get_notification_sender] = lambda: notifier
        if role is None:
            # Nobody signed in, which is the invitee's situation.
            app.dependency_overrides.pop(get_auth_context, None)
        else:
            app.dependency_overrides[get_auth_context] = lambda: _context(role, status)
        return TestClient(app)

    yield factory
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _fresh_limiters():
    """Limiters are module-level singletons; one test must not spend another's
    budget."""
    from app.core.rate_limit import reset_all_limiters

    reset_all_limiters()
    yield
    reset_all_limiters()


def token_of(notifier: CapturingNotifier) -> str:
    return notifier.invites[-1]["url"].rsplit("/", 1)[1]


# -----------------------------------------------------------------------------
# Who may invite
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_admin_may_invite(client, role: str) -> None:
    response = client(role).post(
        INVITES, json={"email": "new@example.com", "full_name": "New Person"}
    )

    assert response.status_code == 202, response.text


def test_a_member_may_not_invite(client, stub) -> None:
    """The HR role. Inviting is creating an account inside the company."""
    response = client("member").post(
        INVITES, json={"email": "new@example.com", "full_name": "New Person"}
    )

    assert response.status_code == 403
    assert not stub.store.get("company_user_invites")


def test_a_member_cannot_invite_themselves_an_admin(client, stub) -> None:
    """The specific escalation the scope exists to stop."""
    response = client("member").post(
        INVITES,
        json={"email": "me-again@example.com", "full_name": "Me", "role": "admin"},
    )

    assert response.status_code == 403
    assert not stub.store.get("company_user_invites")


def test_the_scope_is_absent_from_the_member_role() -> None:
    """Asserted directly, so the mapping cannot drift from the routes.

    If `member` ever gained users:manage, every test above would still pass
    while the intent had gone.
    """
    assert "users:manage" not in scopes_for_role("member")
    assert "users:manage" in scopes_for_role("admin")
    assert "users:manage" in scopes_for_role("owner")


def test_an_unverified_company_may_not_invite(client, stub) -> None:
    """An invitation is an email to an arbitrary address.

    That is the shape of harm H-2 was about, and an unverified company can do
    nothing else here - so sending mail through us before we have accepted it
    would be a spam channel with no legitimate use.
    """
    response = client("owner", status="pending_verification").post(
        INVITES, json={"email": "new@example.com", "full_name": "New Person"}
    )

    assert response.status_code == 403
    assert not stub.store.get("company_user_invites")


def test_an_invitation_cannot_grant_owner_through_the_api(client) -> None:
    """Refused by the schema, before any service code runs."""
    response = client("owner").post(
        INVITES,
        json={"email": "new@example.com", "full_name": "New", "role": "owner"},
    )

    assert response.status_code == 422


# -----------------------------------------------------------------------------
# The response says nothing either way
# -----------------------------------------------------------------------------


def test_an_address_in_use_gets_the_same_response(client, stub) -> None:
    """Identical body and status, so a company cannot probe where people work."""
    from app.core.hashing import hash_secret

    api = client("owner")
    fresh = api.post(INVITES, json={"email": "new@example.com", "full_name": "A"})

    stub.store.setdefault("company_users", []).append(
        {
            "id": str(uuid.uuid4()),
            "company_id": str(uuid.uuid4()),
            "email": "taken@example.com",
            "full_name": "Somebody Else",
            "password_hash": hash_secret(PASSWORD),
            "role": "member",
        }
    )
    taken = api.post(INVITES, json={"email": "taken@example.com", "full_name": "B"})

    assert fresh.status_code == taken.status_code == 202
    assert fresh.json() == taken.json()


def test_the_response_carries_no_token(client, notifier) -> None:
    """The link exists only in the email.

    Returning it would let whoever called the endpoint accept on the
    invitee's behalf, which is the whole point of sending it to them.
    """
    body = client("owner").post(
        INVITES, json={"email": "new@example.com", "full_name": "New Person"}
    ).text

    assert token_of(notifier) not in body
    assert "token" not in body.lower()


# -----------------------------------------------------------------------------
# Accepting, with no account
# -----------------------------------------------------------------------------


def test_the_whole_acceptance_works_unauthenticated(client, notifier, stub) -> None:
    """The invitee has no session, and must not need one.

    Asserted so that adding an auth dependency here later fails loudly rather
    than locking out the only people who use these routes.
    """
    client("owner").post(
        INVITES, json={"email": "new@example.com", "full_name": "New Person"}
    )
    token = token_of(notifier)

    anon = client(role=None)

    described = anon.get(f"{INVITES}/{token}")
    assert described.status_code == 200
    assert described.json()["company_name"] == "New Co"

    assert anon.post(
        f"{INVITES}/{token}/password", json={"password": PASSWORD}
    ).status_code == 200

    confirmed = anon.post(
        f"{INVITES}/{token}/confirm", json={"otp": notifier.otps[-1]}
    )
    assert confirmed.status_code == 201
    assert confirmed.json()["email"] == "new@example.com"
    assert len(stub.store["company_users"]) == 1


def test_confirming_returns_no_session(client, notifier) -> None:
    """A token from an email must not confer a session.

    Proving an address is yours is a smaller claim than being signed in, and
    they sign in normally afterwards.
    """
    client("owner").post(
        INVITES, json={"email": "new@example.com", "full_name": "New Person"}
    )
    token = token_of(notifier)
    anon = client(role=None)
    anon.post(f"{INVITES}/{token}/password", json={"password": PASSWORD})

    response = anon.post(f"{INVITES}/{token}/confirm", json={"otp": notifier.otps[-1]})

    assert response.status_code == 201
    assert not response.cookies
    assert "set-cookie" not in {h.lower() for h in response.headers}


def test_an_unknown_token_is_a_404_with_nothing_in_it(client) -> None:
    anon = client(role=None)

    response = anon.get(f"{INVITES}/{'a' * 43}")

    assert response.status_code == 404


def test_a_malformed_token_is_refused_before_any_lookup(client) -> None:
    """The token is constrained to the shape the generator produces, so a
    path that could never be one is rejected by validation."""
    anon = client(role=None)

    assert anon.get(f"{INVITES}/short").status_code == 422
    assert anon.get(f"{INVITES}/{'!' * 43}").status_code == 422


def test_a_weak_password_is_refused_by_the_shared_policy(client, notifier) -> None:
    """The same rules a registration is held to, not a second copy."""
    client("owner").post(
        INVITES, json={"email": "new@example.com", "full_name": "New Person"}
    )
    anon = client(role=None)

    response = anon.post(
        f"{INVITES}/{token_of(notifier)}/password", json={"password": "short"}
    )

    assert response.status_code == 422


# -----------------------------------------------------------------------------
# What the audit trail says about WHO invited somebody
# -----------------------------------------------------------------------------


def _key_context() -> AuthContext:
    """An API key granted users:manage.

    Outside DEFAULT_SCOPES but grantable explicitly, so this is a caller that
    can exist rather than a hypothetical one.
    """
    return AuthContext(
        company_id=uuid.UUID(NEW_CO),
        company_name="New Co",
        company_status="verified",
        scopes=frozenset({"transfers:read", "users:manage"}),
        actor_type="api_client",
        actor_id=uuid.uuid4(),
        # A key has nobody behind it.
        user_id=None,
        user_email=None,
        role=None,
    )


def test_a_key_is_not_recorded_as_the_person_who_invited(client, stub) -> None:
    """Two columns, two meanings, and they were being conflated.

    actor_type was hardcoded to "company_user" while actor_id received
    context.actor_id - which both credential paths always set. So a key-driven
    invitation was audited as a person, and the key's id was written to
    invited_by, a column meaning "which colleague invited them" that has no
    foreign key to object. Same defect as eec2cb5, in a different service.
    """
    # Build through the fixture first - its factory assigns the auth override
    # itself, so setting the key context beforehand would simply be replaced.
    http = client("owner")
    app.dependency_overrides[get_auth_context] = _key_context
    response = http.post(
        "/api/v1/auth/invites",
        json={"email": "fresh.person@example.com", "full_name": "Fresh Person"},
    )

    assert response.status_code == 202, response.text

    entries = [r for r in stub.store["audit_log"] if r["action"] == "invite.created"]
    assert entries, "the invitation was not audited at all"
    assert entries[-1]["actor_type"] == "api_client"

    invites = stub.store["company_user_invites"]
    assert invites, "no invitation was created"
    # Nobody to name, so the column is empty rather than holding a key id.
    assert invites[-1]["invited_by"] is None


def test_a_person_is_still_recorded_as_the_inviter(client, stub) -> None:
    client("owner").post(
        "/api/v1/auth/invites",
        json={"email": "other.person@example.com", "full_name": "Other Person"},
    )

    entries = [r for r in stub.store["audit_log"] if r["action"] == "invite.created"]
    assert entries[-1]["actor_type"] == "company_user"
    assert stub.store["company_user_invites"][-1]["invited_by"] is not None
