"""The three reads the portal shell and Team page need.

What carries the weight here is what these responses must NOT contain, and who
must not be able to call them.

`GET /auth/invites` is the dangerous one. The invite row holds token_hash,
otp_hash and password_hash: the first two are the credentials that let a holder
create an account against the invitation, and the third is somebody's password.

What these tests actually pin is the EXPLICIT OUTPUT MAPPING - both services
build the response dict field by field, and spreading the raw row instead
fails six of these tests. The narrow select() is a second barrier, so that the
sensitive columns are never read into memory at all; widening it to "*" alone
breaks nothing and no test here claims otherwise.

`GET /auth/users` lists every colleague with their branch, which is exactly the
cross-branch picture that transfer routing withholds from a member. A member
holding `users:manage` would obtain from one endpoint what another denies them -
the shape of C-1 - so the gate is tested rather than assumed.

`GET /auth/session` previously returned an empty full_name, because AuthContext
carries none: the shell had a name after signing in and lost it on reload.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_auth_service, get_db_client
from app.main import app
from app.services.auth_service import AuthContext, AuthService
from app.services.user_service import scopes_for_role
from tests.test_transfer import NEW_CO, StubClient

MUMBAI = "77777777-0000-0000-0000-000000000001"
OWNER = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
MEMBER = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000002")
# Deliberately separate from MEMBER, who is disabled below. A disabled
# account cannot hold a session at all - load_company_user refuses it on
# every request - so asking what the session says about one is asking about
# a state no code path can reach.
ACTIVE = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000003")

TOKEN_HASH = "SENTINEL-invite-token-hash-must-never-be-serialised"
OTP_HASH = "SENTINEL-invite-otp-hash-must-never-be-serialised"
# Sentinels, not credentials. Each is a string these tests search the response
# body for, so a value that should never be serialised is caught by name rather
# than by guessing at a shape. Deliberately not argon2- or hex-formatted, so a
# secret scanner reading this file has nothing to flag.
PASSWORD_HASH = "SENTINEL-password-hash-must-never-be-serialised"


def _ctx(
    *,
    role: str = "owner",
    user: uuid.UUID = OWNER,
    location: str | None = None,
    status: str = "verified",
) -> AuthContext:
    return AuthContext(
        company_id=uuid.UUID(NEW_CO),
        company_name="New Employer Pvt Ltd",
        company_status=status,
        scopes=scopes_for_role(role),
        actor_type="company_user",
        actor_id=user,
        user_id=user,
        user_email="owner@newemployer.example",
        role=role,
        location_id=uuid.UUID(location) if location else None,
    )


@pytest.fixture
def stub() -> StubClient:
    client = StubClient()
    client.store["companies"] = [
        {"id": NEW_CO, "legal_name": "New Employer Pvt Ltd", "status": "verified",
         "verified_domain": "newemployer.example", "hr_system_webhook_url": None},
    ]
    client.store["company_locations"] = [
        {"id": MUMBAI, "company_id": NEW_CO, "name": "Mumbai", "code": None,
         "archived_at": None},
    ]
    client.store["company_users"] = [
        {"id": str(OWNER), "company_id": NEW_CO, "email": "owner@newemployer.example",
         "full_name": "Priya Nair", "role": "owner", "location_id": None,
         "disabled_at": None, "email_verified_at": "2026-10-01T00:00:00+00:00",
         "last_login_at": "2026-10-10T00:00:00+00:00", "sessions_valid_from": None,
         "password_hash": PASSWORD_HASH, "failed_attempts": 0, "locked_until": None,
         "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": str(MEMBER), "company_id": NEW_CO, "email": "ravi@newemployer.example",
         "full_name": "Ravi Kumar", "role": "member", "location_id": MUMBAI,
         "disabled_at": "2026-10-05T00:00:00+00:00", "email_verified_at": None,
         "last_login_at": None, "sessions_valid_from": None,
         "password_hash": PASSWORD_HASH, "failed_attempts": 3,
         "locked_until": "2026-10-06T00:00:00+00:00",
         "created_at": "2026-09-02T00:00:00+00:00"},
        {"id": str(ACTIVE), "company_id": NEW_CO, "email": "asha@newemployer.example",
         "full_name": "Asha Menon", "role": "member", "location_id": MUMBAI,
         "disabled_at": None, "email_verified_at": "2026-10-03T00:00:00+00:00",
         "last_login_at": "2026-10-11T00:00:00+00:00", "sessions_valid_from": None,
         "password_hash": PASSWORD_HASH, "failed_attempts": 0, "locked_until": None,
         "created_at": "2026-09-03T00:00:00+00:00"},
    ]

    future = (datetime.now(timezone.utc) + timedelta(hours=48)).isoformat()
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    client.store["company_user_invites"] = [
        {"id": str(uuid.uuid4()), "company_id": NEW_CO, "email": "new@newemployer.example",
         "full_name": "Fresh Invitee", "role": "member", "location_id": MUMBAI,
         "invited_by": str(OWNER), "token_hash": TOKEN_HASH, "expires_at": future,
         "password_hash": None, "otp_hash": None, "otp_sent_at": None,
         "otp_expires_at": None, "otp_attempts": 0, "otp_sends": 0,
         "consumed_at": None, "invalidated_at": None, "invalidation_reason": None,
         "password_set_at": None, "created_at": "2026-10-09T00:00:00+00:00"},
        {"id": str(uuid.uuid4()), "company_id": NEW_CO, "email": "half@newemployer.example",
         "full_name": "Half Way", "role": "member", "location_id": None,
         "invited_by": str(OWNER), "token_hash": TOKEN_HASH, "expires_at": future,
         "password_hash": PASSWORD_HASH, "otp_hash": OTP_HASH,
         "otp_sent_at": "2026-10-10T00:00:00+00:00", "otp_expires_at": future,
         "otp_attempts": 1, "otp_sends": 1, "consumed_at": None,
         "invalidated_at": None, "invalidation_reason": None,
         "password_set_at": "2026-10-10T00:00:00+00:00",
         "created_at": "2026-10-08T00:00:00+00:00"},
        {"id": str(uuid.uuid4()), "company_id": NEW_CO, "email": "old@newemployer.example",
         "full_name": "Long Gone", "role": "admin", "location_id": None,
         "invited_by": str(OWNER), "token_hash": TOKEN_HASH, "expires_at": past,
         "password_hash": None, "otp_hash": None, "otp_sent_at": None,
         "otp_expires_at": None, "otp_attempts": 0, "otp_sends": 0,
         "consumed_at": None, "invalidated_at": None, "invalidation_reason": None,
         "password_set_at": None, "created_at": "2026-10-01T00:00:00+00:00"},
        {"id": str(uuid.uuid4()), "company_id": NEW_CO, "email": "done@newemployer.example",
         "full_name": "Already In", "role": "member", "location_id": MUMBAI,
         "invited_by": str(OWNER), "token_hash": TOKEN_HASH, "expires_at": past,
         "password_hash": None, "otp_hash": None, "otp_sent_at": None,
         "otp_expires_at": None, "otp_attempts": 0, "otp_sends": 0,
         "consumed_at": "2026-10-02T00:00:00+00:00", "invalidated_at": None,
         "invalidation_reason": None, "password_set_at": "2026-10-02T00:00:00+00:00",
         "created_at": "2026-09-30T00:00:00+00:00"},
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


INVITES = "/api/v1/auth/invites"
USERS = "/api/v1/auth/users"
SESSION = "/api/v1/auth/session"


# -----------------------------------------------------------------------------
# The invite list must not carry credentials
# -----------------------------------------------------------------------------


def test_the_invite_list_carries_no_token_code_or_password(client) -> None:
    """The reason this endpoint needed care at all.

    A token in this response would let anyone who can read it create an
    account as the invitee. This bites when the raw row is spread into the
    response, which is the way it would realistically happen.
    """
    response = client(_ctx()).get(INVITES)

    assert response.status_code == 200, response.text
    body = response.text
    assert TOKEN_HASH not in body
    assert OTP_HASH not in body
    assert PASSWORD_HASH not in body
    assert "token" not in body
    assert "otp" not in body


def test_the_invite_list_reports_a_usable_status(client) -> None:
    """One word for a lifecycle spread across four columns."""
    response = client(_ctx()).get(INVITES)

    by_email = {i["email"]: i["status"] for i in response.json()["invites"]}
    assert by_email == {
        "new@newemployer.example": "pending",
        # Password set, waiting on the code - the state the step 2 live test
        # got stuck in, and invisible before this endpoint existed.
        "half@newemployer.example": "awaiting_code",
        "old@newemployer.example": "expired",
        "done@newemployer.example": "accepted",
    }


def test_an_accepted_invite_is_not_reported_as_expired(client) -> None:
    """Its expiry has passed, but the account exists.

    Reporting "expired" would suggest the invitation failed and invite a
    pointless resend.
    """
    response = client(_ctx()).get(INVITES)

    accepted = next(
        i for i in response.json()["invites"] if i["email"] == "done@newemployer.example"
    )
    assert accepted["status"] == "accepted"


def test_the_invite_list_names_the_branch(client) -> None:
    response = client(_ctx()).get(INVITES)

    fresh = next(
        i for i in response.json()["invites"] if i["email"] == "new@newemployer.example"
    )
    assert fresh["location_name"] == "Mumbai"


def test_a_member_cannot_list_invites(client) -> None:
    response = client(_ctx(role="member", user=MEMBER)).get(INVITES)

    assert response.status_code == 403, response.text


# -----------------------------------------------------------------------------
# The user list
# -----------------------------------------------------------------------------


def test_the_user_list_carries_no_password_or_lockout_state(client) -> None:
    response = client(_ctx()).get(USERS)

    assert response.status_code == 200, response.text
    assert PASSWORD_HASH not in response.text
    assert "password" not in response.text
    assert "locked_until" not in response.text
    assert "failed_attempts" not in response.text


def test_the_user_list_shows_role_branch_and_whether_they_can_sign_in(client) -> None:
    """An admin seeing "disabled" is why somebody is not working, rather than
    guessing."""
    response = client(_ctx()).get(USERS)

    by_email = {u["email"]: u for u in response.json()["users"]}
    assert by_email["owner@newemployer.example"]["role"] == "owner"
    assert by_email["owner@newemployer.example"]["location_name"] is None
    assert by_email["ravi@newemployer.example"]["location_name"] == "Mumbai"
    assert by_email["ravi@newemployer.example"]["disabled"] is True
    assert by_email["ravi@newemployer.example"]["email_verified"] is False


def test_a_member_cannot_list_colleagues(client) -> None:
    """This list IS the cross-branch view routing withholds from a member."""
    response = client(_ctx(role="member", user=MEMBER, location=MUMBAI)).get(USERS)

    assert response.status_code == 403, response.text


@pytest.mark.parametrize("path", [INVITES, USERS])
def test_an_unverified_company_is_refused(client, path: str) -> None:
    response = client(_ctx(status="pending_verification")).get(path)

    assert response.status_code == 403, response.text


# -----------------------------------------------------------------------------
# The session the shell renders from
# -----------------------------------------------------------------------------


def test_the_session_carries_the_name_on_every_call(client) -> None:
    """It used to come back empty.

    AuthContext has no full_name, so the shell showed a name immediately after
    signing in and lost it on refresh.
    """
    response = client(_ctx()).get(SESSION)

    assert response.status_code == 200, response.text
    assert response.json()["user"]["full_name"] == "Priya Nair"


def test_the_session_carries_the_branch(client) -> None:
    """So the portal can label the shell and explain a filtered list.

    Without this a branch member sees a short list of transfers and no reason
    for it, which reads as a broken product rather than a policy.
    """
    response = client(_ctx(role="member", user=ACTIVE, location=MUMBAI)).get(SESSION)

    user = response.json()["user"]
    assert user["location_id"] == MUMBAI
    assert user["location_name"] == "Mumbai"


def test_a_person_with_no_branch_reports_none(client) -> None:
    """Every company not using branches is in this state; it must not look
    like an error."""
    response = client(_ctx()).get(SESSION)

    user = response.json()["user"]
    assert user["location_id"] is None
    assert user["location_name"] is None


# -----------------------------------------------------------------------------
# Managing colleagues through the routes
# -----------------------------------------------------------------------------
# The service tests cover the rules. These cover what only the route decides:
# the scope gate, and whether "leave the branch alone" survives the trip from
# JSON to the service.


def test_a_member_cannot_change_anyone(client) -> None:
    response = client(_ctx(role="member", user=MEMBER)).patch(
        f"{USERS}/{ACTIVE}", json={"role": "admin"}
    )

    assert response.status_code == 403, response.text


def test_a_member_cannot_disable_anyone(client) -> None:
    response = client(_ctx(role="member", user=MEMBER)).put(
        f"{USERS}/{ACTIVE}/disabled", json={"disabled": True}
    )

    assert response.status_code == 403, response.text


def test_a_member_cannot_revoke_an_invitation(client, stub) -> None:
    invite_id = stub.store["company_user_invites"][0]["id"]

    response = client(_ctx(role="member", user=MEMBER)).post(
        f"{INVITES}/{invite_id}/revoke", json={}
    )

    assert response.status_code == 403, response.text


def test_an_admin_changes_a_role_through_the_route(client) -> None:
    response = client(_ctx()).patch(f"{USERS}/{ACTIVE}", json={"role": "admin"})

    assert response.status_code == 200, response.text
    assert response.json()["role"] == "admin"


def test_omitting_the_branch_does_not_clear_it(client, stub) -> None:
    """The route decides this, via model_fields_set.

    Both "leave it alone" and "set it to nothing" arrive as location_id=None
    once parsed, so if the route passed change_location unconditionally, every
    role edit would unroute somebody - and they would then see an empty queue
    with no explanation.
    """
    response = client(_ctx()).patch(f"{USERS}/{ACTIVE}", json={"role": "admin"})

    assert response.status_code == 200, response.text
    assert response.json()["location_id"] == MUMBAI
    row = next(u for u in stub.store["company_users"] if u["id"] == str(ACTIVE))
    assert row["location_id"] == MUMBAI


def test_sending_a_null_branch_clears_it(client, stub) -> None:
    """The other half of the same distinction, which is why the field being
    present has to mean something different from its value."""
    response = client(_ctx()).patch(
        f"{USERS}/{ACTIVE}", json={"location_id": None}
    )

    assert response.status_code == 200, response.text
    assert response.json()["location_id"] is None


def test_disabled_is_required_rather_than_defaulted(client) -> None:
    """The two sides are "keeps working" and "stops now", so a request that
    omitted it would be picking one."""
    response = client(_ctx()).put(f"{USERS}/{ACTIVE}/disabled", json={})

    assert response.status_code == 422, response.text


def test_an_unknown_field_is_refused(client) -> None:
    response = client(_ctx()).patch(
        f"{USERS}/{ACTIVE}", json={"role": "admin", "company_id": "x"}
    )

    assert response.status_code == 422, response.text


@pytest.mark.parametrize("status", ["pending_verification", "suspended"])
def test_an_unverified_company_cannot_manage_its_team(client, status: str) -> None:
    response = client(_ctx(status=status)).patch(
        f"{USERS}/{ACTIVE}", json={"role": "admin"}
    )

    assert response.status_code == 403, response.text


def test_an_admin_cannot_demote_themselves_through_the_route(client) -> None:
    """The route has to tell the service WHO is acting.

    The service refuses self-demotion, but only if acting_user_id arrives.
    Passing None there disabled the guard and no test noticed - a guard that
    exists in the service and is defeated by the route is the C-1 shape, so
    the wiring is tested here rather than assumed.
    """
    response = client(_ctx(role="admin", user=ACTIVE)).patch(
        f"{USERS}/{ACTIVE}", json={"role": "member"}
    )

    assert response.status_code == 409, response.text
    assert "your own role" in response.json()["error"]["message"]


def test_an_admin_cannot_disable_themselves_through_the_route(client) -> None:
    """Same wiring, the other guard. Succeeding would end the session making
    the request."""
    response = client(_ctx(role="admin", user=ACTIVE)).put(
        f"{USERS}/{ACTIVE}/disabled", json={"disabled": True}
    )

    assert response.status_code == 409, response.text
    assert "your own account" in response.json()["error"]["message"]
