"""Per-company rate limits on the transfer endpoints.

WHY THESE EXIST
---------------
All nine transfer routes were unlimited. The company directory was the worst of
them: prefix search returns up to twenty rows a call, so an authenticated
company could walk the entire customer list. A probe against a 108-company
directory discovered all 108 without being throttled once - which hands an
attacker the map of who is on the platform, and therefore who to register a
lookalike against.

The limits are keyed by the authenticated company, not by IP. Every route here
is authenticated, and an API client picks its own egress address; the company id
is the thing actually known about the caller.

Each route is asserted against the SPECIFIC bucket it should consult, by
exhausting that bucket and then making one request. Issuing a full budget of
real requests per route would be slow enough that this would end up untested,
and the buckets differ deliberately - a read route sharing the directory budget
would be a real bug that a "some limiter fired" assertion would miss.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_db_client
from app.api.v1.transfers import (
    limit_directory_lookup,
    limit_transfer_create,
    limit_transfer_read,
    limit_transfer_write,
)
from app.main import app
from app.services.auth_service import AuthContext
from tests.test_transfer import StubClient

HEADERS = {"X-Requested-With": "DocFlowPortal"}


def _context(company_id: uuid.UUID) -> AuthContext:
    return AuthContext(
        company_id=company_id,
        company_name="Test Company",
        company_status="verified",
        scopes=frozenset({"transfers:read", "transfers:write"}),
        actor_type="company_user",
        actor_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        user_email="person@example.com",
        role="owner",
    )


@pytest.fixture
def company():
    """A signed-in verified company, with a stubbed database behind it."""
    company_id = uuid.uuid4()
    context = _context(company_id)
    app.dependency_overrides[get_auth_context] = lambda: context
    app.dependency_overrides[get_db_client] = lambda: StubClient()
    yield company_id, TestClient(app)
    app.dependency_overrides.clear()


def _exhaust(dependency, company_id: uuid.UUID) -> None:
    """Spend this company's entire budget in one bucket."""
    limiter = dependency.limiter
    key = f"{dependency.bucket}:{company_id}"
    for _ in range(limiter.limit):
        limiter.check(key)


def _request(client: TestClient, method: str, path: str):
    if method == "GET":
        return client.get(path, headers=HEADERS)
    return client.post(path, json={}, headers=HEADERS)


# (method, path, the limiter the route must consult)
ROUTES = [
    ("GET", "/api/v1/transfers/companies/lookup?name=acme", limit_directory_lookup),
    ("POST", "/api/v1/transfers", limit_transfer_create),
    ("GET", "/api/v1/transfers", limit_transfer_read),
    (
        "GET",
        f"/api/v1/transfers/{uuid.uuid4()}",
        limit_transfer_read,
    ),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/start", limit_transfer_write),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/receipts", limit_transfer_write),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/complete", limit_transfer_write),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/fail", limit_transfer_write),
    ("POST", f"/api/v1/transfers/{uuid.uuid4()}/cancel", limit_transfer_write),
]


@pytest.mark.parametrize("method,path,dependency", ROUTES)
def test_every_transfer_route_is_rate_limited(company, method, path, dependency) -> None:
    company_id, client = company

    # Before the budget is spent, the limiter is not what answers.
    assert _request(client, method, path).status_code != 429

    _exhaust(dependency, company_id)

    response = _request(client, method, path)
    assert response.status_code == 429, (
        f"{method} {path} is not limited by {dependency.bucket}"
    )
    assert "Retry-After" in response.headers, "a 429 without Retry-After invites a retry loop"


def test_directory_lookup_does_not_share_a_budget_with_reads(company) -> None:
    """Separate buckets, or ordinary dashboard use would starve the search box.

    The reverse matters more: if reads shared the directory's tight budget,
    someone would eventually raise that budget to make the dashboard usable and
    quietly reopen enumeration.
    """
    company_id, client = company
    _exhaust(limit_directory_lookup, company_id)

    assert (
        client.get(
            "/api/v1/transfers/companies/lookup?name=acme", headers=HEADERS
        ).status_code
        == 429
    )
    assert client.get("/api/v1/transfers", headers=HEADERS).status_code != 429


def test_the_budget_is_per_company(company) -> None:
    """One company exhausting a bucket must not throttle everyone else."""
    company_id, client = company
    _exhaust(limit_directory_lookup, company_id)
    assert (
        client.get(
            "/api/v1/transfers/companies/lookup?name=acme", headers=HEADERS
        ).status_code
        == 429
    )

    other = _context(uuid.uuid4())
    app.dependency_overrides[get_auth_context] = lambda: other
    assert (
        TestClient(app)
        .get("/api/v1/transfers/companies/lookup?name=acme", headers=HEADERS)
        .status_code
        != 429
    )


def test_directory_enumeration_is_bounded(company) -> None:
    """The original finding, as a test: the whole directory was walkable.

    Asserts the caller cannot see more of the directory than its budget allows,
    rather than asserting an exact count - the point is that the ceiling exists,
    not what it happens to be set to today.
    """
    company_id, client = company

    directory = [
        {
            "id": str(uuid.uuid4()),
            "legal_name": f"Company {index:04d}",
            "status": "verified",
            "verified_domain": f"c{index:04d}.example",
        }
        for index in range(500)
    ]
    stub = StubClient()
    stub.store["companies"] = directory
    app.dependency_overrides[get_db_client] = lambda: stub

    budget = limit_directory_lookup.limiter.limit
    accepted = 0
    for _ in range(budget * 2):
        response = client.get(
            "/api/v1/transfers/companies/lookup?name=Com", headers=HEADERS
        )
        if response.status_code == 429:
            break
        accepted += 1

    assert accepted <= budget, "the directory budget did not hold"
    assert accepted < budget * 2, "the caller was never throttled at all"
