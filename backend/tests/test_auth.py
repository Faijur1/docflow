"""Auth service and tenant-scoping tests.

These run entirely in-process against a stub Supabase client, so no database is
required. The stub mimics only the PostgREST query-builder methods this code
actually uses, and - importantly - it enforces the .eq() filters, so a missing
tenant filter shows up as a test failure rather than passing silently.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.schema_rules import enforce as enforce_checks
from fastapi.testclient import TestClient

from app.api.deps import AuthenticationError, get_auth_service
from app.core.hashing import generate_api_key, parse_api_key, verify_api_key_secret
from app.main import app
from app.schemas.auth import ApiKeyCreateRequest, CompanyRegistrationRequest
from app.services.auth_service import AuthService


# -----------------------------------------------------------------------------
# Stub Supabase client
# -----------------------------------------------------------------------------


class _Query:
    def __init__(self, store: dict, table: str) -> None:
        self._store = store
        self._table = table
        self._filters: list[tuple[str, object]] = []
        self._op = "select"
        self._payload: dict = {}
        self._embed_companies = False

    # --- builder methods ---
    def select(self, columns: str = "*"):
        self._op = "select"
        self._embed_companies = "companies(" in columns
        return self

    def insert(self, data: dict):
        self._op = "insert"
        self._payload = data
        return self

    def update(self, data: dict):
        self._op = "update"
        self._payload = data
        return self

    def delete(self):
        self._op = "delete"
        return self

    def eq(self, column: str, value):
        self._filters.append((column, value))
        return self

    def is_(self, column: str, value):
        self._filters.append((column, None if value == "null" else value))
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    # --- execution ---
    def _matches(self, row: dict) -> bool:
        return all(row.get(col) == val for col, val in self._filters)

    def execute(self):
        rows = self._store.setdefault(self._table, [])

        if self._op == "insert":
            row = dict(self._payload)
            row.setdefault("id", str(uuid.uuid4()))
            row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            row.setdefault("revoked_at", None)
            row.setdefault("last_used_at", None)
            row.setdefault("expires_at", None)
            row.setdefault("verified_at", None)
            # company_users.email is globally unique in the schema.
            if self._table == "company_users" and any(
                r.get("email") == row.get("email") for r in rows
            ):
                raise RuntimeError("23505 duplicate key value")
            enforce_checks(self._table, row)
            rows.append(row)
            return _Result([row])

        matched = [r for r in rows if self._matches(r)]

        if self._op == "update":
            for row in matched:
                candidate = {**row, **self._payload}
                enforce_checks(self._table, candidate)
                row.update(self._payload)
            return _Result(matched)

        if self._op == "delete":
            for row in matched:
                rows.remove(row)
                # company_api_keys and company_users both declare
                # ON DELETE CASCADE from companies, so deleting a company takes
                # its credentials with it. Without this the stub leaves orphans
                # the real database never would.
                if self._table == "companies":
                    for child in ("company_api_keys", "company_users"):
                        self._store[child] = [
                            r for r in self._store.get(child, [])
                            if r.get("company_id") != row.get("id")
                        ]
            return _Result(matched)

        # select - resolve the companies embed the auth query relies on
        if self._embed_companies:
            out = []
            for row in matched:
                enriched = dict(row)
                company = next(
                    (
                        c
                        for c in self._store.get("companies", [])
                        if c["id"] == row.get("company_id")
                    ),
                    None,
                )
                enriched["companies"] = company
                out.append(enriched)
            return _Result(out)

        return _Result([dict(r) for r in matched])


class _Result:
    def __init__(self, data: list) -> None:
        self.data = data


class StubClient:
    def __init__(self) -> None:
        self.store: dict[str, list[dict]] = {
            "companies": [], "company_api_keys": [], "company_users": [],
        }

    def table(self, name: str) -> _Query:
        return _Query(self.store, name)


@pytest.fixture
def db() -> StubClient:
    return StubClient()


@pytest.fixture
def service(db: StubClient) -> AuthService:
    return AuthService(db)


def _verify(db: StubClient, company_id: str) -> None:
    """Move a company to 'verified' so its keys can authenticate."""
    for company in db.store["companies"]:
        if company["id"] == company_id:
            company["status"] = "verified"
            company["verified_at"] = datetime.now(timezone.utc).isoformat()


OWNER_PASSWORD = "Str0ng-Passw0rd!"


def _register(service: AuthService, name: str, email: str):
    """Register a company. Returns (company, key_row, plaintext, owner)."""
    return service.register_company(
        CompanyRegistrationRequest(
            legal_name=name,
            contact_email=email,
            owner={
                "full_name": "Owner Person",
                # Unique per company: company_users.email is globally unique.
                "email": f"owner+{email}",
                "password": OWNER_PASSWORD,
            },
        )
    )


# -----------------------------------------------------------------------------
# Key generation and hashing
# -----------------------------------------------------------------------------


def test_generated_key_matches_schema_constraints() -> None:
    generated = generate_api_key()

    # Must satisfy company_api_keys_prefix_format.
    assert generated.prefix.startswith(("dfk_live_", "dfk_test_"))
    assert len(generated.prefix) == len("dfk_test_") + 8
    # Must satisfy company_api_keys_hash_format.
    assert generated.hash.startswith("$argon2")
    # The plaintext must never appear inside what we store.
    assert generated.plaintext not in generated.hash


def test_key_roundtrips_through_parse_and_verify() -> None:
    generated = generate_api_key()
    parsed = parse_api_key(generated.plaintext)

    assert parsed is not None
    prefix, secret = parsed
    assert prefix == generated.prefix
    assert verify_api_key_secret(secret, generated.hash)
    assert not verify_api_key_secret("wrong-secret", generated.hash)


def test_malformed_keys_are_rejected_by_parser() -> None:
    for bad in ["", "garbage", "dfk_live_short_x", "Bearer dfk_live_aaaaaaaa_" + "a" * 43]:
        assert parse_api_key(bad) is None


# -----------------------------------------------------------------------------
# Registration
# -----------------------------------------------------------------------------


def test_registration_creates_pending_company_with_unusable_key(
    service: AuthService, db: StubClient
) -> None:
    company, _key, plaintext, _owner = _register(service, "Acme Pvt Ltd", "hr@acme.example")

    assert company["status"] == "pending_verification"
    # The key exists but must not authenticate before verification.
    assert service.authenticate(plaintext) is None

    _verify(db, company["id"])
    assert service.authenticate(plaintext) is not None


def test_registration_never_persists_the_plaintext_key(
    service: AuthService, db: StubClient
) -> None:
    _company, _key, plaintext, _owner = _register(service, "Acme Pvt Ltd", "hr@acme.example")
    _prefix, secret = parse_api_key(plaintext)

    stored = db.store["company_api_keys"][0]
    assert secret not in str(stored)
    assert stored["key_hash"].startswith("$argon2")


# -----------------------------------------------------------------------------
# Authentication
# -----------------------------------------------------------------------------


@pytest.fixture
def verified_company(service: AuthService, db: StubClient):
    company, _key, plaintext, _owner = _register(service, "Acme Pvt Ltd", "hr@acme.example")
    _verify(db, company["id"])
    return company, plaintext


def test_authenticate_returns_context_scoped_to_the_owning_company(
    service: AuthService, verified_company
) -> None:
    company, plaintext = verified_company
    context = service.authenticate(plaintext)

    assert context is not None
    assert str(context.company_id) == company["id"]
    assert context.has_scope("transfers:read")
    assert not context.has_scope("keys:manage")  # not in the default set


def test_revoked_key_stops_authenticating(
    service: AuthService, verified_company, db: StubClient
) -> None:
    company, plaintext = verified_company
    key_id = db.store["company_api_keys"][0]["id"]

    assert service.authenticate(plaintext) is not None
    service.revoke_api_key(uuid.UUID(company["id"]), uuid.UUID(key_id))
    assert service.authenticate(plaintext) is None


def test_expired_key_is_rejected(
    service: AuthService, verified_company, db: StubClient
) -> None:
    _company, plaintext = verified_company
    db.store["company_api_keys"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()

    assert service.authenticate(plaintext) is None


def test_unparseable_expiry_fails_closed(
    service: AuthService, verified_company, db: StubClient
) -> None:
    _company, plaintext = verified_company
    db.store["company_api_keys"][0]["expires_at"] = "not-a-timestamp"

    assert service.authenticate(plaintext) is None


def test_suspended_company_cannot_authenticate(
    service: AuthService, verified_company, db: StubClient
) -> None:
    _company, plaintext = verified_company
    db.store["companies"][0]["status"] = "suspended"

    assert service.authenticate(plaintext) is None


def test_valid_secret_against_another_companys_prefix_fails(
    service: AuthService, db: StubClient
) -> None:
    """A secret is only valid for the key it was minted for."""
    company_a, _k, key_a, _o1 = _register(service, "Alpha Ltd", "hr@alpha.example")
    company_b, _k2, key_b, _o2 = _register(service, "Beta Ltd", "hr@beta.example")
    _verify(db, company_a["id"])
    _verify(db, company_b["id"])

    prefix_a, _secret_a = parse_api_key(key_a)
    _prefix_b, secret_b = parse_api_key(key_b)

    # Company B's secret bolted onto company A's prefix.
    assert service.authenticate(f"{prefix_a}_{secret_b}") is None


# -----------------------------------------------------------------------------
# Tenant isolation
# -----------------------------------------------------------------------------


def test_company_cannot_list_another_companys_keys(
    service: AuthService, db: StubClient
) -> None:
    company_a, _k, _p, _o1 = _register(service, "Alpha Ltd", "hr@alpha.example")
    company_b, _k2, _p2, _o2 = _register(service, "Beta Ltd", "hr@beta.example")

    keys_a = service.list_api_keys(uuid.UUID(company_a["id"]))
    keys_b = service.list_api_keys(uuid.UUID(company_b["id"]))

    assert len(keys_a) == 1 and len(keys_b) == 1
    assert keys_a[0].id != keys_b[0].id


def test_company_cannot_revoke_another_companys_key(
    service: AuthService, db: StubClient
) -> None:
    company_a, _k, _p, _o1 = _register(service, "Alpha Ltd", "hr@alpha.example")
    company_b, _k2, key_b_plain, _o2 = _register(service, "Beta Ltd", "hr@beta.example")
    _verify(db, company_b["id"])

    b_key_id = next(
        row["id"]
        for row in db.store["company_api_keys"]
        if row["company_id"] == company_b["id"]
    )

    # Company A tries to revoke company B's key by id.
    from app.core.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        service.revoke_api_key(uuid.UUID(company_a["id"]), uuid.UUID(b_key_id))

    # B's key still works - the attempt changed nothing.
    assert service.authenticate(key_b_plain) is not None


def test_listed_keys_never_expose_hashes(service: AuthService) -> None:
    company, _k, _p, _owner_row = _register(service, "Alpha Ltd", "hr@alpha.example")
    keys = service.list_api_keys(uuid.UUID(company["id"]))

    serialized = keys[0].model_dump_json()
    assert "key_hash" not in serialized
    assert "argon2" not in serialized


# -----------------------------------------------------------------------------
# HTTP layer
# -----------------------------------------------------------------------------


@pytest.fixture
def client(db: StubClient):
    app.dependency_overrides[get_auth_service] = lambda: AuthService(db)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_register_endpoint_returns_key_once(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "HR@Acme.Example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": "Str0ng-Passw0rd!",
            },
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["company"]["status"] == "pending_verification"
    # Email was normalised to lowercase, satisfying the DB constraint.
    assert body["company"]["contact_email"] == "hr@acme.example"
    assert body["initial_key"]["plaintext_key"].startswith("dfk_")
    # The response must not carry the hash.
    assert "key_hash" not in response.text


def test_register_rejects_unknown_fields(client: TestClient) -> None:
    """A caller must not be able to smuggle in a privileged field."""
    response = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "hr@acme.example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": "Str0ng-Passw0rd!",
            },
            "status": "verified",  # attempt to self-verify
        },
    )
    assert response.status_code == 422


def test_register_validates_pan_format(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "hr@acme.example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": "Str0ng-Passw0rd!",
            },
            "pan": "NOTAPAN",
        },
    )
    assert response.status_code == 422
    assert "pan" in response.text.lower()


def test_protected_endpoint_requires_credentials(client: TestClient) -> None:
    response = client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")
    assert response.json()["error"]["message"] == "Invalid or missing credentials."


def test_bad_and_missing_credentials_are_indistinguishable(client: TestClient) -> None:
    missing = client.get("/api/v1/auth/me")
    malformed = client.get(
        "/api/v1/auth/me", headers={"Authorization": "Bearer nonsense"}
    )
    well_formed_but_wrong = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer dfk_test_aaaaaaaa_" + "a" * 43},
    )

    bodies = {
        missing.json()["error"]["message"],
        malformed.json()["error"]["message"],
        well_formed_but_wrong.json()["error"]["message"],
    }
    assert len(bodies) == 1  # one message for every failure mode
    assert {missing.status_code, malformed.status_code,
            well_formed_but_wrong.status_code} == {401}


def test_me_endpoint_returns_own_company(client: TestClient, db: StubClient) -> None:
    registration = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "hr@acme.example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": "Str0ng-Passw0rd!",
            },
        },
    ).json()
    _verify(db, registration["company"]["id"])
    key = registration["initial_key"]["plaintext_key"]

    response = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {key}"}
    )

    assert response.status_code == 200
    assert response.json()["company"]["id"] == registration["company"]["id"]


def test_key_management_requires_scope(client: TestClient, db: StubClient) -> None:
    """The default key set does not include keys:manage."""
    registration = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "hr@acme.example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": "Str0ng-Passw0rd!",
            },
        },
    ).json()
    _verify(db, registration["company"]["id"])
    key = registration["initial_key"]["plaintext_key"]

    response = client.get(
        "/api/v1/auth/api-keys", headers={"Authorization": f"Bearer {key}"}
    )
    assert response.status_code == 403

    # Grant the scope and the same key now works.
    db.store["company_api_keys"][0]["scopes"].append("keys:manage")
    response = client.get(
        "/api/v1/auth/api-keys", headers={"Authorization": f"Bearer {key}"}
    )
    assert response.status_code == 200


def test_registration_is_rate_limited(client: TestClient) -> None:
    """The registration budget is small and must actually be enforced."""
    from app.core.config import settings

    last = None
    for i in range(settings.RATE_LIMIT_REGISTER_PER_HOUR + 2):
        last = client.post(
            "/api/v1/auth/register",
            json={
                "legal_name": f"Company {i}",
                "contact_email": f"hr{i}@example.example",
                "owner": {
                    "full_name": "Owner Person",
                    "email": f"owner{i}@example.example",
                    "password": "Str0ng-Passw0rd!",
                },
            },
        )

    assert last.status_code == 429
    assert "Retry-After" in last.headers


# -----------------------------------------------------------------------------
# CORS preflight
# -----------------------------------------------------------------------------


def test_preflight_allows_the_csrf_header(client: TestClient) -> None:
    """The portal sends the CSRF header on every request.

    If it is missing from allow_headers, Starlette answers the preflight with
    400 "Disallowed CORS headers" - which the browser reports only as a generic
    CORS failure, pointing the reader at origins rather than at headers. This
    pins the two together so adding a required header without allowing it fails
    here rather than in a browser console.
    """
    from app.api.deps import CSRF_HEADER

    response = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": f"content-type,{CSRF_HEADER.lower()}",
        },
    )

    assert response.status_code == 200, response.text
    allowed = response.headers.get("access-control-allow-headers", "").lower()
    assert CSRF_HEADER.lower() in allowed


def test_download_filename_is_readable_by_the_portal(client: TestClient) -> None:
    """Content-Disposition must be exposed, or the portal cannot read it.

    It is not a CORS-safelisted response header, so a browser hides it from
    script on a cross-origin response even though the header was sent. The
    symptom is not an error - it is headers.get() returning null and the
    download silently acquiring an invented name.

    That matters because the server names these files deliberately: from the
    document type, never from the name the releasing company uploaded, since
    those routinely contain the employee's own name. Hiding the header would
    push that naming rule into the browser to be reimplemented.
    """
    response = client.get(
        "/api/v1/health", headers={"Origin": "http://localhost:3000"}
    )

    exposed = response.headers.get("access-control-expose-headers", "").lower()
    assert "content-disposition" in exposed


def test_preflight_still_refuses_an_unlisted_origin(client: TestClient) -> None:
    """Widening headers must not have widened origins."""
    response = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "https://not-our-site.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert "access-control-allow-origin" not in response.headers


def test_credentialed_cors_never_uses_a_wildcard(client: TestClient) -> None:
    """A wildcard origin is rejected by browsers when credentials are included,
    and session cookies require credentials."""
    response = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert response.headers.get("access-control-allow-credentials") == "true"


# -----------------------------------------------------------------------------
# Owner account creation at registration
# -----------------------------------------------------------------------------


def test_registration_creates_an_owner_who_can_sign_in(
    service: AuthService, db: StubClient
) -> None:
    """The gap this closes: a company nobody could log in to."""
    from app.services.user_service import UserService

    company, _key, _plaintext, owner = _register(
        service, "Acme Pvt Ltd", "hr@acme.example"
    )

    assert owner["role"] == "owner"
    assert owner["company_id"] == company["id"]

    _verify(db, company["id"])
    authed = UserService(db).authenticate_company_user(
        email=owner["email"], password=OWNER_PASSWORD
    )
    assert str(authed.company_id) == company["id"]
    assert authed.role == "owner"


def test_owner_password_is_never_stored_in_plaintext(
    service: AuthService, db: StubClient
) -> None:
    _register(service, "Acme Pvt Ltd", "hr@acme.example")
    stored = db.store["company_users"][0]

    assert OWNER_PASSWORD not in str(stored)
    assert stored["password_hash"].startswith("$argon2")


def test_registration_response_never_echoes_the_password(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "hr@acme.example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": "Str0ng-Passw0rd!",
            },
        },
    )

    assert response.status_code == 201
    assert "Str0ng-Passw0rd!" not in response.text
    assert "password" not in response.json()["owner"]
    assert response.json()["owner"]["role"] == "owner"


def test_weak_owner_password_is_rejected_with_specifics(client: TestClient) -> None:
    """The caller must learn WHICH requirement failed."""
    response = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "hr@acme.example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": "alllowercaseletters",
            },
        },
    )

    assert response.status_code == 422
    body = response.text.lower()
    assert "uppercase" in body
    assert "number" in body
    assert "symbol" in body
    # And the attempted password is not echoed back.
    assert "alllowercaseletters" not in response.text


def test_a_duplicate_owner_email_rolls_the_company_back(
    service: AuthService, db: StubClient
) -> None:
    """A failed registration must not leave a company nobody can reach."""
    from app.services.auth_service import RegistrationConflictError

    _register(service, "First Ltd", "hr@first.example")
    companies_before = len(db.store["companies"])

    # Same owner email, different company: company_users.email is globally unique.
    with pytest.raises(RegistrationConflictError):
        service.register_company(
            CompanyRegistrationRequest(
                legal_name="Second Ltd",
                contact_email="hr@second.example",
                owner={
                    "full_name": "Owner Person",
                    "email": "owner+hr@first.example",
                    "password": OWNER_PASSWORD,
                },
            )
        )

    assert len(db.store["companies"]) == companies_before
    assert len(db.store["company_api_keys"]) == companies_before


def test_duplicate_owner_email_gives_the_same_message_as_a_company_clash(
    service: AuthService,
) -> None:
    """Otherwise registration becomes a way to test who already has an account."""
    from app.services.auth_service import RegistrationConflictError

    _register(service, "First Ltd", "hr@first.example")

    with pytest.raises(RegistrationConflictError) as owner_clash:
        service.register_company(
            CompanyRegistrationRequest(
                legal_name="Second Ltd",
                contact_email="hr@second.example",
                owner={
                    "full_name": "Owner Person",
                    "email": "owner+hr@first.example",
                    "password": OWNER_PASSWORD,
                },
            )
        )

    assert "already registered" in str(owner_clash.value)


# -----------------------------------------------------------------------------
# A claimed domain is not a verified one
# -----------------------------------------------------------------------------


def test_registration_derives_the_claim_from_the_owners_address(
    service: AuthService, db: StubClient
) -> None:
    """The registrant's own address is the only source for the claim.

    Taking the domain as its own field is what let a registration from a free
    provider assert a corporate domain and have it stored in a column named
    "verified".
    """
    company, _key, _plain, _owner = service.register_company(
        CompanyRegistrationRequest(
            legal_name="Acme Pvt Ltd",
            contact_email="accounts@acme.example",
            owner={
                "full_name": "Owner Person",
                "email": "hr@acme.example",
                "password": OWNER_PASSWORD,
            },
        )
    )

    assert company["claimed_domain"] == "acme.example"


def test_registration_never_sets_a_verified_domain(
    service: AuthService, db: StubClient
) -> None:
    """Nothing about signing up establishes control of a domain.

    Null here means unproven, and the directory's domain lookup finding
    nothing is the correct consequence rather than a regression.
    """
    company, _key, _plain, _owner = _register(service, "Acme", "hr@acme.example")

    assert company.get("verified_domain") is None
    assert company.get("domain_verified_at") is None


def test_a_free_provider_registration_claims_the_free_provider(
    service: AuthService, db: StubClient
) -> None:
    """The claim describes where they can receive mail, not who they are.

    This is the case the old field made invisible: the company may well be
    real, and the evidence for that is documents rather than a domain.
    """
    company, _key, _plain, _owner = service.register_company(
        CompanyRegistrationRequest(
            legal_name="Small Co",
            contact_email="smallco@gmail.com",
            # Required on this path: there is no domain to prove control of,
            # so the evidence has to be a registration number.
            gstin="29AAAASDSD54D55",
            owner={
                "full_name": "Owner Person",
                "email": "smallco.owner@gmail.com",
                "password": OWNER_PASSWORD,
            },
        )
    )

    assert company["claimed_domain"] == "gmail.com"
    assert company.get("verified_domain") is None
    # Routed to documents, so a person reads the GSTIN rather than a code
    # being sent to a mailbox that proves nothing about the company.
    assert company["verification_path"] == "documents"


def test_the_api_no_longer_accepts_a_domain_at_registration(
    client: TestClient,
) -> None:
    """The payload forbids extras, so a client sending it is told, not ignored.

    Being ignored silently would be worse: the caller would believe they had
    set something.
    """
    response = client.post(
        "/api/v1/auth/register",
        json={
            "legal_name": "Acme Pvt Ltd",
            "contact_email": "hr@acme.example",
            "verified_domain": "someone-elses-domain.example",
            "owner": {
                "full_name": "Owner Person",
                "email": "owner@acme.example",
                "password": OWNER_PASSWORD,
            },
        },
    )

    assert response.status_code == 422


# -----------------------------------------------------------------------------
# domain_of
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address,expected",
    [
        ("hr@acme.example", "acme.example"),
        ("HR@ACME.EXAMPLE", "acme.example"),
        ("hr@www.acme.example", "acme.example"),
        ("hr@acme.example.", "acme.example"),
        ("hr@mail.corp.acme.example", "mail.corp.acme.example"),
        ("first.last+tag@acme.example", "acme.example"),
    ],
)
def test_domain_of_normalises(address: str, expected: str) -> None:
    from app.core.email_domains import domain_of

    assert domain_of(address) == expected


@pytest.mark.parametrize("address", ["", "no-at-sign", "hr@", "hr@localhost", "hr@..."])
def test_domain_of_returns_none_rather_than_raising(address: str) -> None:
    """A registration must not fail on a value that is only ever advisory."""
    from app.core.email_domains import domain_of

    assert domain_of(address) is None


def test_a_corporate_registration_is_routed_to_the_domain_path(
    service: AuthService, db: StubClient
) -> None:
    """No documents required: the mailbox is the evidence to be collected."""
    company, _key, _plain, _owner = _register(service, "Acme", "hr@acme.example")

    assert company["verification_path"] == "domain"
    assert company["claimed_domain"] == "acme.example"
    # Proven later, by a code. Registration alone proves nothing.
    assert company.get("verified_domain") is None


def test_a_free_provider_registration_without_documents_is_refused() -> None:
    """The one case registration now rejects outright.

    Not a judgement about the company - running on Gmail is ordinary for
    smaller Indian employers - but there is no domain to check, so something
    else has to be offered.
    """
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as caught:
        CompanyRegistrationRequest(
            legal_name="Small Co",
            contact_email="smallco@gmail.com",
            owner={
                "full_name": "Owner Person",
                "email": "smallco.owner@gmail.com",
                "password": OWNER_PASSWORD,
            },
        )

    assert "GSTIN or CIN" in str(caught.value)


def test_every_method_the_api_serves_survives_a_preflight(client: TestClient) -> None:
    """The method equivalent of the CSRF-header test above, which did not exist.

    PUT was absent from allow_methods while two routes used it:
    /auth/users/{id}/disabled and /employees/{id}/location. Starlette answers
    that preflight with 400 "Disallowed method", and a browser reports it only
    as a generic network failure - so the portal said "we couldn't reach the
    service" about a backend that was running, reachable and correct. Both
    routes had passing tests, because TestClient and Python's requests send no
    preflight at all.

    Driven from the app's own routes, so a route added with a new verb fails
    here rather than in somebody's browser console.
    """
    from app.main import app

    served = {
        method.upper()
        for operations in app.openapi()["paths"].values()
        for method in operations
    }
    assert served, "no routes found; this test would pass vacuously"

    refused = {}
    for method in sorted(served):
        response = client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "content-type",
            },
        )
        if response.status_code != 200:
            refused[method] = response.status_code

    assert not refused, (
        f"CORS refuses methods the API serves: {refused}. A browser reports "
        f"this as a connection failure, not as a CORS problem."
    )
