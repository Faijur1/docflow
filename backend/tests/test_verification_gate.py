"""The company verification gate.

WHY THIS FILE EXISTS
--------------------
RequireVerifiedCompany was written, documented, and applied to nothing. The
docstring on the session endpoint claimed "every endpoint that moves employee
data is behind RequireVerifiedCompany" while the dependency appeared in exactly
zero route definitions, and an unverified company could create transfers and
trigger consent emails naming itself as the recipient of someone's employment
documents. The whole suite passed throughout, before and after the fix, because
nothing here tested the wiring - only the pieces.

So these tests assert the wiring, not the helper. The helper working is not the
property that failed.

The gate is exercised by overriding get_auth_context rather than by driving a
real sign-in: what is under test is whether a route refuses a caller whose
company is not verified, and that is independent of how the caller authenticated.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_auth_service, get_db_client
from app.main import app
from app.services.auth_service import AuthContext, AuthService
from tests.test_transfer import StubClient

ALL_SCOPES = frozenset(
    {
        "transfers:read",
        "transfers:write",
        "consents:read",
        "consents:write",
        "employees:read",
        "employees:write",
        "audit:read",
        "keys:manage",
    }
)

COMPANY_ID = uuid.uuid4()


def _context(status: str) -> AuthContext:
    """A caller with every scope, differing only in company status.

    Every scope on purpose: a 403 from this fixture can then only be the
    verification gate, never a missing permission.
    """
    return AuthContext(
        company_id=COMPANY_ID,
        company_name="Test Company",
        company_status=status,
        scopes=ALL_SCOPES,
        actor_type="company_user",
        actor_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        user_email="person@example.com",
        role="owner",
    )


@pytest.fixture
def as_company():
    """Drive the app as a company in a given verification status.

    The database is stubbed as well as the auth context. A verified caller gets
    past the gate and into a handler, and that handler must not then reach for a
    real Supabase connection - a network error there would be indistinguishable
    from the gate having let the request through, which is the thing being
    measured.
    """
    stub = StubClient()

    def factory(status: str) -> TestClient:
        app.dependency_overrides[get_auth_context] = lambda: _context(status)
        app.dependency_overrides[get_db_client] = lambda: stub
        app.dependency_overrides[get_auth_service] = lambda: AuthService(stub)
        return TestClient(app)

    yield factory
    app.dependency_overrides.clear()


# Every route that moves employee data, or is a step towards doing so.
# (method, path, json body or None)
GATED_ROUTES = [
    ("GET", "/api/v1/transfers/companies/lookup?name=acme", None),
    ("POST", "/api/v1/transfers", {}),
    ("GET", "/api/v1/transfers", None),
    ("GET", f"/api/v1/transfers/{uuid.uuid4()}", None),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/start", None),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/receipts", {}),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/complete", None),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/fail", {}),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/cancel", None),
    ("POST", "/api/v1/consent/requests", {}),
    ("GET", f"/api/v1/consent/status/{uuid.uuid4()}", None),
    ("GET", "/api/v1/audit/entries", None),
    ("GET", f"/api/v1/audit/transfers/{uuid.uuid4()}", None),
    ("GET", f"/api/v1/audit/consents/{uuid.uuid4()}/verify", None),
]

UNVERIFIED_STATUSES = ["pending_verification", "suspended", "deactivated"]


def _call(client: TestClient, method: str, path: str, body):
    headers = {"X-Requested-With": "DocFlowPortal"}
    if method == "GET":
        return client.get(path, headers=headers)
    return client.post(path, json=body if body is not None else {}, headers=headers)


@pytest.mark.parametrize("method,path,body", GATED_ROUTES)
@pytest.mark.parametrize("status", UNVERIFIED_STATUSES)
def test_unverified_company_is_refused(
    as_company, status: str, method: str, path: str, body
) -> None:
    """403 before anything else happens.

    Asserted as 403 specifically, not "any error": a 404 or 422 would mean the
    request reached routing or validation and the gate is not what stopped it.
    """
    response = _call(as_company(status), method, path, body)
    assert response.status_code == 403, (
        f"{method} {path} allowed a company in status {status!r} "
        f"(got {response.status_code})"
    )


@pytest.mark.parametrize("method,path,body", GATED_ROUTES)
def test_verified_company_passes_the_gate(as_company, method: str, path: str, body) -> None:
    """The gate must not lock out the companies it exists to admit.

    These requests are expected to fail for other reasons - the transfer ids are
    invented, the bodies are empty - so this asserts only that the failure is
    NOT the verification gate. Anything except 403 means the request got past it.
    """
    response = _call(as_company("verified"), method, path, body)
    assert response.status_code != 403, (
        f"{method} {path} refused a VERIFIED company - the gate is too broad"
    )


# -----------------------------------------------------------------------------
# Routes that must stay open, and why
# -----------------------------------------------------------------------------

UNGATED_ROUTES = [
    # A pending company must be able to read its own status, or the "awaiting
    # verification" notice it is supposed to see becomes unreachable.
    ("GET", "/api/v1/auth/session"),
    ("GET", "/api/v1/auth/me"),
    # Revoking a credential is a security action. It must never depend on the
    # account being in good standing.
    ("GET", "/api/v1/auth/keys"),
]


@pytest.mark.parametrize("method,path", UNGATED_ROUTES)
def test_status_and_credential_routes_stay_open(as_company, method: str, path: str) -> None:
    response = _call(as_company("pending_verification"), method, path, None)
    assert response.status_code != 403, (
        f"{method} {path} must stay reachable for an unverified company"
    )


def test_employee_consent_routes_do_not_depend_on_company_standing() -> None:
    """An employee's rights are not contingent on the company's status.

    The consent portal authenticates the employee's own token, not a company
    credential. Gating these would mean suspending a company silently strips the
    employee's ability to withdraw consent - backwards, and a DPDP problem.
    """
    client = TestClient(app)
    response = client.get(f"/api/v1/consent/notice/{'a' * 43}")
    assert response.status_code != 403
