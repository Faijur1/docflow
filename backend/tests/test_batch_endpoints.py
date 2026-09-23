"""The two manifest endpoints.

What matters here is not that a CSV becomes transfers - test_batch_service
covers that - but the things only an endpoint can get wrong: which routes the
paths resolve to, what comes back before the work is done, and whether one
company can read another's batch.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context, get_auth_service, get_db_client
from app.main import app
from app.services.auth_service import AuthContext, AuthService
from tests.test_transfer import NEW_CO, OLD_CO, StubClient

ALL_SCOPES = frozenset(
    {
        "transfers:read",
        "transfers:write",
        "consents:read",
        "consents:write",
        "employees:read",
        "employees:write",
    }
)

HEADER = "employee_full_name,employee_email,from_company_id,requested_documents"


def _context(company_id: str = NEW_CO, status: str = "verified") -> AuthContext:
    return AuthContext(
        company_id=uuid.UUID(company_id),
        company_name="New Co",
        company_status=status,
        scopes=ALL_SCOPES,
        actor_type="company_user",
        actor_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        user_email="person@example.com",
        role="owner",
    )


@pytest.fixture
def stub() -> StubClient:
    client = StubClient()
    for company_id, name in ((OLD_CO, "Old Co"), (NEW_CO, "New Co")):
        client.store["companies"].append(
            {"id": company_id, "legal_name": name, "status": "verified"}
        )
    return client


@pytest.fixture
def client(stub: StubClient):
    def factory(company_id: str = NEW_CO) -> TestClient:
        app.dependency_overrides[get_auth_context] = lambda: _context(company_id)
        app.dependency_overrides[get_db_client] = lambda: stub
        app.dependency_overrides[get_auth_service] = lambda: AuthService(stub)
        return TestClient(app)

    yield factory
    app.dependency_overrides.clear()


def manifest(*lines: str) -> bytes:
    return ("\n".join([HEADER, *lines]) + "\n").encode()


def row(email: str = "asha@example.com", company: str = OLD_CO) -> str:
    return f"Asha Menon,{email},{company},salary_slip"


def upload(api: TestClient, raw: bytes):
    return api.post(
        "/api/v1/transfers/batches",
        files={"file": ("manifest.csv", raw, "text/csv")},
    )


# -----------------------------------------------------------------------------
# Upload
# -----------------------------------------------------------------------------


def test_a_manifest_is_accepted_and_processed(client, stub) -> None:
    api = client()

    response = upload(api, manifest(row(), row(email="ravi@example.com")))

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["accepted"] == 2
    assert body["rejected"] == []

    # TestClient runs background tasks before returning, so by now the work
    # is done - which is also how the collect endpoint's purge is tested.
    assert len(stub.store["transfers"]) == 2


def test_the_response_is_202_because_the_work_is_not_done_yet() -> None:
    """201 would claim the transfers exist when only the rows do."""
    from app.main import app as application

    route = application.openapi()["paths"]["/api/v1/transfers/batches"]["post"]
    assert "202" in route["responses"]


def test_rows_refused_at_validation_come_back_immediately(client) -> None:
    """Without polling: an operator who uploaded a bad file should not have to
    ask twice to find out."""
    api = client()

    response = upload(api, manifest(row(), row(email="not-an-address")))

    body = response.json()
    assert body["accepted"] == 1
    assert len(body["rejected"]) == 1
    assert body["rejected"][0]["row_number"] == 3
    assert body["rejected"][0]["error_code"] == "invalid_row"


def test_a_file_that_is_not_a_manifest_is_a_400(client) -> None:
    api = client()

    response = upload(api, b"this is not a csv at all")

    assert response.status_code == 400
    assert "manifest" in response.json()["error"]["message"].lower()


def test_an_oversized_manifest_is_refused_as_a_manifest_problem(client) -> None:
    """Not a 413 about a document: this endpoint takes no documents, and
    saying so would send the reader looking at the wrong limit."""
    from app.core.config import settings

    api = client()
    response = upload(api, b"x" * (settings.BULK_MAX_BYTES + 1))

    assert response.status_code == 400


def test_uploading_the_same_file_twice_creates_one_batch(client, stub) -> None:
    api = client()
    raw = manifest(row())

    first = upload(api, raw).json()
    second = upload(api, raw).json()

    assert first["id"] == second["id"]
    assert len(stub.store["transfers"]) == 1


def test_no_consent_request_is_sent_by_uploading(client, stub) -> None:
    """Creating a transfer emails nobody, and bulk must not change that.

    A manifest uploaded by mistake is then a cleanup rather than fifty
    employees who cannot be un-emailed.
    """
    api = client()

    upload(api, manifest(row(), row(email="ravi@example.com")))

    assert not stub.store.get("consent_tokens")


# -----------------------------------------------------------------------------
# Reading a batch back
# -----------------------------------------------------------------------------


def test_the_uploader_sees_every_row(client) -> None:
    api = client()
    batch_id = upload(api, manifest(row(), row(email="bad"))).json()["id"]

    response = api.get(f"/api/v1/transfers/batches/{batch_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["row_count"] == 2
    assert {r["status"] for r in body["rows"]} == {"created", "failed"}


def test_another_company_is_told_it_does_not_exist(client) -> None:
    """404 rather than 403: a refusal that confirms the batch exists is a
    refusal that leaks."""
    api = client()
    batch_id = upload(api, manifest(row())).json()["id"]

    other = client(company_id=OLD_CO)
    response = other.get(f"/api/v1/transfers/batches/{batch_id}")

    assert response.status_code == 404


def test_the_batch_response_carries_no_personal_data(client) -> None:
    """The schema forbids extra fields, so this asserts the values too."""
    api = client()
    batch_id = upload(
        api, manifest(f"Asha Menon,asha.private@example.com,{OLD_CO},salary_slip")
    ).json()["id"]

    body = api.get(f"/api/v1/transfers/batches/{batch_id}").text

    assert "asha.private" not in body
    assert "Asha" not in body


# -----------------------------------------------------------------------------
# Routing
# -----------------------------------------------------------------------------


def test_batches_is_not_swallowed_by_the_transfer_id_route(client) -> None:
    """"/transfers/batches" must not be read as a transfer whose id is
    "batches".

    A literal path segment competing with a parameterised one is decided by
    declaration order, which is invisible at the call site and easy to undo by
    moving a route.
    """
    api = client()

    response = upload(api, manifest(row()))

    assert response.status_code == 202
    # A 422 would mean it matched /{transfer_id} and failed to parse a UUID.
    assert response.status_code != 422


def test_reading_a_batch_does_not_match_the_transfer_route(client) -> None:
    api = client()
    batch_id = upload(api, manifest(row())).json()["id"]

    response = api.get(f"/api/v1/transfers/batches/{batch_id}")

    assert response.status_code == 200
    assert "row_count" in response.json()


def test_an_unverified_company_cannot_upload(stub) -> None:
    """The C-1 gate, on a route that creates transfers in bulk."""
    app.dependency_overrides[get_auth_context] = lambda: _context(
        status="pending_verification"
    )
    app.dependency_overrides[get_db_client] = lambda: stub
    app.dependency_overrides[get_auth_service] = lambda: AuthService(stub)
    try:
        api = TestClient(app)
        response = upload(api, manifest(row()))
        assert response.status_code == 403
    finally:
        app.dependency_overrides.clear()
