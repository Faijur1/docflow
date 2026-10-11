"""Authentication service: company registration, API key issuance and checking.

LOGGING RULE FOR THIS MODULE: never log a plaintext key, a secret fragment, or a
stored hash. The key prefix is safe (it is non-secret by construction and shown
in the dashboard) and is the correlation handle to use instead.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from postgrest.exceptions import APIError
from supabase import Client

from app.core.config import settings
from app.core.exceptions import DocFlowError, NotFoundError
from app.core.email_domains import domain_of, verification_path_for
from app.core.hashing import (
    generate_api_key,
    parse_api_key,
    perform_dummy_verification,
    verify_api_key_secret,
)
from app.schemas.auth import (
    ApiKeyCreateRequest,
    ApiKeyPublic,
    CompanyRegistrationRequest,
)

logger = logging.getLogger(__name__)

# PostgreSQL unique-violation SQLSTATE, surfaced by PostgREST as a string code.
_UNIQUE_VIOLATION = "23505"

# How stale last_used_at may become before we write it again. Updating on every
# request would add a database write to the hot path for no operational gain.
_LAST_USED_REFRESH_SECONDS = 300


class RegistrationConflictError(DocFlowError):
    status_code = 409
    message = "A company with these details is already registered."


@dataclass(frozen=True, slots=True)
class AuthContext:
    """The authenticated caller, however they authenticated.

    Two credential types produce this: an API key (a machine) and a session
    cookie (a person). Downstream code should not care which - except the audit
    trail, which records actor_type so a person and an integration remain
    distinguishable after the fact.

    Frozen because nothing downstream may ever reassign company_id - that field
    is the tenant boundary for the whole request.
    """

    company_id: UUID
    company_name: str
    company_status: str
    scopes: frozenset[str]
    # 'api_client' or 'company_user', matching the actor_type enum.
    actor_type: str = "api_client"
    # The acting credential or person. This is what lands in audit_log.actor_id.
    actor_id: UUID | None = None
    # Set only on an API-key request.
    api_key_id: UUID | None = None
    key_prefix: str | None = None
    # Set only on a session request.
    user_id: UUID | None = None
    user_email: str | None = None
    role: str | None = None
    # Which branch this person belongs to, read from the CURRENT row rather
    # than the token - so a transfer between branches applies on the next
    # request, exactly as a role change does. Null for an API key, and for a
    # person at a company that does not use branches.
    location_id: UUID | None = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    @property
    def restricted_to_location(self) -> bool:
        """Whether this caller sees only their own branch's releases.

        Three callers are deliberately unrestricted, and each for a different
        reason. An API key has no branch, and filtering one would break every
        integration that exists. An owner or admin bypasses by design - that
        is the escalation path, and the route by which an untagged employee
        gets routed at all. And a person with no branch set is at a company
        that is not using branches, where filtering would empty their list.

        The actor_type arm is belt-and-braces: nothing sets location_id on an
        API key's context, so the final check already covers it and removing
        the arm fails no test. It stays because "a key is never restricted"
        should be stated where it is decided rather than inferred from another
        constructor three files away.
        """
        if self.actor_type != "company_user":
            return False
        if (self.role or "") in {"owner", "admin"}:
            return False
        return self.location_id is not None


class AuthService:
    def __init__(self, db: Client) -> None:
        self._db = db

    # -------------------------------------------------------------------------
    # Registration
    # -------------------------------------------------------------------------

    def register_company(
        self, payload: CompanyRegistrationRequest
    ) -> tuple[dict, dict, str, dict]:
        """Create a company, its first API key, and its first user.

        Returns (company_row, api_key_row, plaintext_key, owner_row).

        All three are created together on purpose. Registering a company
        without a user produced something nobody could sign in to: the API key
        authenticates a machine, and there was no account behind the login
        page. If any step fails the earlier ones are undone, so registration
        never leaves a half-made company.

        The company starts in 'pending_verification' and neither credential
        will let it act until an operator verifies it - issuance and
        authorisation are separate concerns.
        """
        company_data = {
            "legal_name": payload.legal_name,
            "contact_email": payload.contact_email,
            "contact_phone": payload.contact_phone,
            "cin": payload.cin,
            "pan": payload.pan,
            "gstin": payload.gstin,
            # Derived from the person signing up, never taken as its own
            # field. A separate input is what allowed a registration from a
            # free-provider address to assert a corporate domain and have it
            # stored in a column called "verified".
            #
            # This is a CLAIM. verified_domain stays null until something
            # actually establishes control.
            "claimed_domain": domain_of(payload.owner.email),
            # Which question this registrant is being asked, derived from the
            # same address as the claim so the two cannot disagree. A routing
            # record, not a judgement: both paths end at a human decision.
            "verification_path": verification_path_for(payload.owner.email),
            "status": "pending_verification",
        }

        try:
            result = self._db.table("companies").insert(company_data).execute()
        except APIError as exc:
            if exc.code == _UNIQUE_VIOLATION:
                # Do not echo which field collided: that would turn registration
                # into an oracle for "is this company already a customer?".
                logger.info("Registration conflict for a duplicate identifier")
                raise RegistrationConflictError from None
            logger.exception("Company registration failed")
            raise

        company = result.data[0]

        # Issue the first key. If this fails the company row would be orphaned
        # without credentials, so we roll it back by hand - PostgREST gives us
        # no cross-request transaction.
        try:
            api_key_row, plaintext = self.issue_api_key(
                company_id=UUID(company["id"]),
                payload=ApiKeyCreateRequest(name="Initial key"),
            )
        except Exception:
            logger.exception(
                "Key issuance failed after company creation; rolling back company %s",
                company["id"],
            )
            self._rollback_company(company["id"])
            raise

        # Imported here rather than at module scope: user_service imports from
        # this package, and a top-level import would be circular.
        from app.services.user_service import DuplicateUserError, UserService

        try:
            owner = UserService(self._db).create_company_user(
                company_id=UUID(company["id"]),
                email=payload.owner.email,
                full_name=payload.owner.full_name,
                password=payload.owner.password,
                role="owner",
            )
        except DuplicateUserError:
            # Same generic answer as a duplicate company identifier. Saying
            # "that address already has an account" would turn registration
            # into a way to test who is already a customer.
            logger.info("Registration conflict on the owner email")
            self._rollback_company(company["id"])
            raise RegistrationConflictError from None
        except Exception:
            logger.exception(
                "Owner creation failed after company creation; rolling back company %s",
                company["id"],
            )
            self._rollback_company(company["id"])
            raise

        logger.info(
            "Registered company %s with owner %s", company["id"], owner["id"]
        )
        return company, api_key_row, plaintext, owner

    def _rollback_company(self, company_id: str) -> None:
        """Undo a partial registration.

        PostgREST gives us no transaction across requests, so this is by hand.
        company_api_keys and company_users both cascade from companies, so
        deleting the company is sufficient.
        """
        try:
            self._db.table("companies").delete().eq("id", company_id).execute()
        except Exception:
            # Worth knowing about: a company left in this state has no
            # credentials and cannot be registered again under the same
            # identifiers.
            logger.error(
                "Rollback failed for company %s; it may be orphaned", company_id,
                exc_info=True,
            )

    # -------------------------------------------------------------------------
    # API key issuance
    # -------------------------------------------------------------------------

    def issue_api_key(
        self, company_id: UUID, payload: ApiKeyCreateRequest
    ) -> tuple[dict, str]:
        """Mint a key for a company. Returns (row, plaintext_key).

        The plaintext is returned to the caller once and never persisted.
        """
        generated = generate_api_key()

        expires_at = None
        if payload.expires_in_days is not None:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(days=payload.expires_in_days)
            ).isoformat()

        row_data = {
            "company_id": str(company_id),
            "name": payload.name,
            "key_prefix": generated.prefix,
            "key_hash": generated.hash,
            "scopes": payload.scopes,
            "expires_at": expires_at,
        }

        result = self._db.table("company_api_keys").insert(row_data).execute()
        row = result.data[0]

        # Prefix only - never the key.
        logger.info(
            "Issued API key %s for company %s", generated.prefix, company_id
        )
        return row, generated.plaintext

    def list_api_keys(self, company_id: UUID) -> list[ApiKeyPublic]:
        """List a company's keys. Scoped by company_id - never unscoped."""
        result = (
            self._db.table("company_api_keys")
            .select("id,name,key_prefix,scopes,created_at,expires_at,revoked_at,last_used_at")
            .eq("company_id", str(company_id))
            .order("created_at", desc=True)
            .execute()
        )
        return [ApiKeyPublic(**row) for row in result.data]

    def revoke_api_key(self, company_id: UUID, key_id: UUID) -> None:
        """Revoke one key belonging to this company.

        The company_id filter is part of the UPDATE, not a check performed after
        fetching. A caller cannot revoke another tenant's key even by guessing
        its id, and gets a 404 rather than a 403 so the id is not confirmed.
        """
        result = (
            self._db.table("company_api_keys")
            .update({"revoked_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", str(key_id))
            .eq("company_id", str(company_id))
            .is_("revoked_at", "null")
            .execute()
        )
        if not result.data:
            raise NotFoundError("API key not found.")

        logger.info("Revoked API key %s for company %s", key_id, company_id)

    # -------------------------------------------------------------------------
    # API key verification
    # -------------------------------------------------------------------------

    def authenticate(self, presented_key: str) -> AuthContext | None:
        """Verify a presented API key.

        Returns None for every failure mode - malformed, unknown, wrong secret,
        revoked, expired, or an unverified/suspended company. The caller turns
        that into one generic 401. Distinguishing the cases would tell an
        attacker which keys exist and which companies are live.
        """
        parsed = parse_api_key(presented_key)
        if parsed is None:
            # Still burn the work: a malformed key must not be measurably
            # cheaper to reject than a well-formed one.
            perform_dummy_verification()
            return None

        prefix, secret = parsed

        result = (
            self._db.table("company_api_keys")
            .select(
                "id,company_id,key_hash,scopes,expires_at,revoked_at,last_used_at,"
                "companies(id,legal_name,status)"
            )
            .eq("key_prefix", prefix)
            .limit(1)
            .execute()
        )

        if not result.data:
            perform_dummy_verification()
            return None

        row = result.data[0]

        # Verify the secret BEFORE checking revocation or expiry, so those
        # checks cost the same whether or not the secret was correct.
        if not verify_api_key_secret(secret, row["key_hash"]):
            logger.info("Failed key verification for prefix %s", prefix)
            return None

        if row["revoked_at"] is not None:
            logger.info("Rejected revoked key %s", prefix)
            return None

        if self._is_expired(row["expires_at"]):
            logger.info("Rejected expired key %s", prefix)
            return None

        company = row.get("companies")
        if not company:
            logger.warning("Key %s has no associated company", prefix)
            return None

        # An unvetted, suspended, or offboarded company cannot act, regardless
        # of holding a technically valid credential.
        if company["status"] != "verified":
            logger.info(
                "Rejected key %s: company status is %s", prefix, company["status"]
            )
            return None

        self._touch_last_used(row)

        return AuthContext(
            company_id=UUID(company["id"]),
            company_name=company["legal_name"],
            company_status=company["status"],
            scopes=frozenset(row.get("scopes") or []),
            actor_type="api_client",
            actor_id=UUID(row["id"]),
            api_key_id=UUID(row["id"]),
            key_prefix=prefix,
        )

    # -------------------------------------------------------------------------
    # Internals
    # -------------------------------------------------------------------------

    @staticmethod
    def _is_expired(expires_at: str | None) -> bool:
        if expires_at is None:
            return False
        try:
            expiry = datetime.fromisoformat(expires_at)
        except ValueError:
            # An unparseable expiry is treated as expired: fail closed.
            logger.warning("Unparseable expires_at on an API key")
            return True
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return expiry <= datetime.now(timezone.utc)

    def _touch_last_used(self, row: dict) -> None:
        """Refresh last_used_at, at most every few minutes.

        Best-effort telemetry: a failure here must never fail a request that has
        already authenticated successfully.
        """
        now = datetime.now(timezone.utc)
        last_used = row.get("last_used_at")

        if last_used is not None:
            try:
                previous = datetime.fromisoformat(last_used)
                if previous.tzinfo is None:
                    previous = previous.replace(tzinfo=timezone.utc)
                if (now - previous).total_seconds() < _LAST_USED_REFRESH_SECONDS:
                    return
            except ValueError:
                pass  # Unparseable, so just refresh it.

        try:
            (
                self._db.table("company_api_keys")
                .update({"last_used_at": now.isoformat()})
                .eq("id", row["id"])
                .execute()
            )
        except Exception:
            logger.warning("Could not update last_used_at", exc_info=settings.DEBUG)

    def get_company(self, company_id: UUID) -> dict:
        result = (
            self._db.table("companies")
            .select("id,legal_name,contact_email,status,verified_at,created_at")
            .eq("id", str(company_id))
            .limit(1)
            .execute()
        )
        if not result.data:
            raise NotFoundError("Company not found.")
        return result.data[0]
