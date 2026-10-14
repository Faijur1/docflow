"""Company users and platform admins: creation and password sign-in.

LOGIN SECURITY, STATED EXPLICITLY
--------------------------------
* One generic failure message. "No such account" and "wrong password" must be
  indistinguishable, or the form becomes a way to enumerate who has an account.
* Timing equalised. A missing account still performs a password verification
  against a dummy hash, so a non-existent address is not measurably faster.
* Temporary lockout after repeated failures - temporary, unlike the consent
  OTP's permanent kill, because a password is something a person is expected to
  retry and an attacker-triggered permanent lock would be a denial of service
  against the legitimate user.
* Argon2id for storage, the same hasher the API keys use.

NOTHING HERE LOGS A PASSWORD, A HASH, OR A SESSION TOKEN.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from supabase import Client

from app.core.config import settings
from app.core.exceptions import DocFlowError
from app.core.hashing import hash_secret, normalize_email
from app.core.password_policy import describe_failure
from app.core.hashing import _hasher as _argon2  # single configured hasher

logger = logging.getLogger(__name__)

# Verified against when an account does not exist, so the miss costs the same as
# a hit. Computed once at import.
_DUMMY_HASH = hash_secret(secrets.token_urlsafe(32))

# What each role may do. Company users get scopes derived from their role rather
# than stored per user: a role is reviewable, a per-user scope list drifts.
_ROLE_SCOPES: dict[str, frozenset[str]] = {
    "owner": frozenset({
        "transfers:read", "transfers:write", "consents:read", "consents:write",
        "employees:read", "employees:write", "audit:read", "keys:manage",
        "locations:manage", "users:manage",
    }),
    "admin": frozenset({
        "transfers:read", "transfers:write", "consents:read", "consents:write",
        "employees:read", "employees:write", "audit:read", "keys:manage",
        "locations:manage", "users:manage",
    }),
    "member": frozenset({
        "transfers:read", "transfers:write", "consents:read", "consents:write",
        "employees:read", "employees:write",
    }),
}


def scopes_for_role(role: str) -> frozenset[str]:
    return _ROLE_SCOPES.get(role, frozenset())


class InvalidCredentialsError(DocFlowError):
    """One message for every sign-in failure, so nothing can be enumerated."""

    status_code = 401
    message = "Those sign-in details are not correct."


class AccountLockedError(DocFlowError):
    status_code = 429
    message = (
        "Too many failed sign-in attempts. Please wait a few minutes and try again."
    )


class AccountDisabledError(DocFlowError):
    status_code = 403
    message = "This account has been disabled. Contact your administrator."


class DuplicateUserError(DocFlowError):
    status_code = 409
    message = "An account already exists for that email address."



@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """A signed-in person."""

    id: UUID
    email: str
    full_name: str
    role: str
    # None for a platform admin, who belongs to no tenant.
    company_id: UUID | None
    company_status: str | None
    company_name: str | None
    # Which branch they belong to, so the portal can both label the shell and
    # explain a filtered list. None for a platform admin, and for anyone at a
    # company that does not use branches.
    location_id: UUID | None = None
    location_name: str | None = None


def company_user_public(row: dict, location_name: str | None) -> dict:
    """The shape both the list and the mutations return.

    One function rather than two copies: CompanyUserPublic forbids extras, so
    a divergence would surface as a 500 rather than as a quietly different
    response, but not duplicating it is better than relying on that.

    Never password_hash, failed_attempts, locked_until or sessions_valid_from.
    """
    location_id = row.get("location_id")
    return {
        "id": row["id"],
        "email": row["email"],
        "full_name": row["full_name"],
        "role": row["role"],
        "location_id": location_id,
        "location_name": location_name,
        # A disabled account cannot sign in. Shown so an admin can see why
        # somebody is not working rather than guessing.
        "disabled": bool(row.get("disabled_at")),
        "email_verified": bool(row.get("email_verified_at")),
        "last_login_at": row.get("last_login_at"),
    }


class UserService:
    def __init__(self, db: Client) -> None:
        self._db = db

    # =========================================================================
    # Creation
    # =========================================================================

    def create_company_user(
        self,
        *,
        company_id: UUID,
        email: str,
        full_name: str,
        password: str,
        role: str = "member",
    ) -> dict:
        """Create a person who can sign in for a company."""
        self._assert_password_acceptable(password)
        normalized = normalize_email(email)

        row = {
            "company_id": str(company_id),
            "email": normalized,
            "full_name": full_name.strip(),
            "password_hash": hash_secret(password),
            "role": role,
        }

        try:
            result = self._db.table("company_users").insert(row).execute()
        except Exception as exc:
            if "23505" in str(exc) or "duplicate" in str(exc).lower():
                raise DuplicateUserError from None
            raise

        created = result.data[0]
        logger.info("Created company user %s for company %s", created["id"], company_id)
        return created

    def create_company_user_with_hash(
        self,
        *,
        company_id: UUID,
        email: str,
        full_name: str,
        password_hash: str,
        role: str = "member",
        location_id: str | None = None,
        email_verified: bool = False,
    ) -> dict:
        """Create a user from an already-hashed password.

        Used by the invitation flow, where the password was chosen and hashed
        at one step and the account is created at a later one, after the code
        has been confirmed. The plaintext is not available here and must not
        be: holding it across two requests to re-hash at the end would mean
        storing a password in a form that could be read.

        email_verified is set by the caller rather than defaulted, because the
        only caller that can honestly set it is one that has just watched the
        person receive a code at that address.
        """
        row = {
            "company_id": str(company_id),
            "email": normalize_email(email),
            "full_name": full_name.strip(),
            "password_hash": password_hash,
            "role": role,
            "location_id": location_id,
        }
        if email_verified:
            row["email_verified_at"] = datetime.now(timezone.utc).isoformat()

        try:
            result = self._db.table("company_users").insert(row).execute()
        except Exception as exc:
            if "23505" in str(exc) or "duplicate" in str(exc).lower():
                raise DuplicateUserError from None
            raise

        created = result.data[0]
        logger.info(
            "Created company user %s for company %s from an invitation",
            created["id"],
            company_id,
        )
        return created

    def create_platform_admin(
        self, *, email: str, full_name: str, password: str
    ) -> dict:
        """Create a platform operator. Reachable only from the CLI."""
        self._assert_password_acceptable(password)
        row = {
            "email": normalize_email(email),
            "full_name": full_name.strip(),
            "password_hash": hash_secret(password),
        }
        try:
            result = self._db.table("platform_admins").insert(row).execute()
        except Exception as exc:
            if "23505" in str(exc) or "duplicate" in str(exc).lower():
                raise DuplicateUserError from None
            raise

        created = result.data[0]
        logger.info("Created platform admin %s", created["id"])
        return created

    # =========================================================================
    # Sign-in
    # =========================================================================

    def authenticate_company_user(
        self, *, email: str, password: str
    ) -> AuthenticatedUser:
        row = self._sign_in("company_users", email, password)

        company = (
            self._db.table("companies")
            .select("id,legal_name,status")
            .eq("id", row["company_id"])
            .limit(1)
            .execute()
        ).data

        if not company:
            # A user whose company vanished cannot act; treat as bad credentials
            # rather than explaining the inconsistency to the caller.
            logger.error("Company user %s has no company row", row["id"])
            raise InvalidCredentialsError

        location_id = row.get("location_id")
        return AuthenticatedUser(
            id=UUID(row["id"]),
            email=row["email"],
            full_name=row["full_name"],
            role=row["role"],
            company_id=UUID(company[0]["id"]),
            company_status=company[0]["status"],
            company_name=company[0]["legal_name"],
            location_id=UUID(location_id) if location_id else None,
            location_name=self.branch_name(
                UUID(company[0]["id"]), UUID(location_id)
            ) if location_id else None,
        )

    def branch_name(self, company_id: UUID, location_id: UUID) -> str | None:
        """The branch's display name, scoped to the company.

        Scoped even though the id came from the user's own row: a lookup that
        matched on id alone would return another company's branch name if the
        two ever disagreed, and a name is the one part of this that gets shown
        to a person.
        """
        rows = (
            self._db.table("company_locations")
            .select("name")
            .eq("id", str(location_id))
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        return rows[0]["name"] if rows else None

    def list_company_users(self, company_id: UUID) -> list[dict]:
        """Everyone with an account at this company.

        An explicit projection, never select("*"): the row carries
        password_hash, failed_attempts, locked_until and sessions_valid_from,
        and a response model that happened to drop them would be a protection
        that holds only until somebody adds a field.
        """
        rows = (
            self._db.table("company_users")
            .select(
                "id,email,full_name,role,location_id,disabled_at,"
                "email_verified_at,last_login_at,created_at"
            )
            .eq("company_id", str(company_id))
            .order("created_at", desc=False)
            .execute()
        ).data

        names = {
            str(r["id"]): r["name"]
            for r in (
                self._db.table("company_locations")
                .select("id,name")
                .eq("company_id", str(company_id))
                .execute()
            ).data
        }
        return [
            company_user_public(
                r,
                names.get(str(r.get("location_id"))) if r.get("location_id") else None,
            )
            for r in rows
        ]

    def authenticate_platform_admin(
        self, *, email: str, password: str
    ) -> AuthenticatedUser:
        row = self._sign_in("platform_admins", email, password)
        return AuthenticatedUser(
            id=UUID(row["id"]),
            email=row["email"],
            full_name=row["full_name"],
            role="platform_admin",
            company_id=None,
            company_status=None,
            company_name=None,
        )

    # =========================================================================
    # Lookup for session validation
    # =========================================================================

    def load_company_user(self, user_id: UUID) -> dict | None:
        """Re-read a user on every request, so a disabled account stops working."""
        rows = (
            self._db.table("company_users")
            # location_id is part of the authenticated identity: without it in
            # this projection the location filter reads None for everybody and
            # silently lets every branch see every release.
            .select(
                "id,company_id,email,full_name,role,disabled_at,"
                "sessions_valid_from,location_id"
            )
            .eq("id", str(user_id))
            .limit(1)
            .execute()
        ).data
        if not rows or rows[0].get("disabled_at") is not None:
            return None
        return rows[0]

    def load_company(self, company_id: str | UUID) -> dict | None:
        rows = (
            self._db.table("companies")
            .select("id,legal_name,status")
            .eq("id", str(company_id))
            .limit(1)
            .execute()
        ).data
        return rows[0] if rows else None

    def load_platform_admin(self, admin_id: UUID) -> dict | None:
        rows = (
            self._db.table("platform_admins")
            .select("id,email,full_name,disabled_at,sessions_valid_from")
            .eq("id", str(admin_id))
            .limit(1)
            .execute()
        ).data
        if not rows or rows[0].get("disabled_at") is not None:
            return None
        return rows[0]

    # =========================================================================
    # Internals
    # =========================================================================

    def _sign_in(self, table: str, email: str, password: str) -> dict:
        normalized = normalize_email(email)

        rows = (
            self._db.table(table)
            .select("*")
            .eq("email", normalized)
            .limit(1)
            .execute()
        ).data

        if not rows:
            # Burn the same work as a real verification, so a missing account is
            # not measurably faster than a wrong password.
            self._dummy_verify()
            raise InvalidCredentialsError

        row = rows[0]

        if row.get("disabled_at") is not None:
            self._dummy_verify()
            raise AccountDisabledError

        if self._is_locked(row.get("locked_until")):
            self._dummy_verify()
            logger.info("Sign-in refused for a locked account in %s", table)
            raise AccountLockedError

        if not self._verify(password, row.get("password_hash", "")):
            self._record_failure(table, row)
            raise InvalidCredentialsError

        self._record_success(table, row["id"])
        return row

    @staticmethod
    def _verify(password: str, stored_hash: str) -> bool:
        try:
            return _argon2.verify(stored_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    @staticmethod
    def _dummy_verify() -> None:
        try:
            _argon2.verify(_DUMMY_HASH, "invalid")
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            pass

    @staticmethod
    def _is_locked(locked_until: str | None) -> bool:
        if not locked_until:
            return False
        try:
            moment = datetime.fromisoformat(locked_until)
        except (ValueError, TypeError):
            # Unreadable lock timestamp: treat as locked. Fail closed on a
            # request path.
            return True
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment > datetime.now(timezone.utc)

    def _record_failure(self, table: str, row: dict) -> None:
        attempts = int(row.get("failed_attempts") or 0) + 1
        payload: dict = {"failed_attempts": attempts}

        if attempts >= settings.LOGIN_MAX_ATTEMPTS:
            # Temporary, not permanent: a permanent lock triggered by an
            # attacker would lock the legitimate user out for good.
            payload["locked_until"] = (
                datetime.now(timezone.utc)
                + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
            ).isoformat()
            payload["failed_attempts"] = 0
            logger.warning("Account in %s locked after %s failures", table, attempts)

        try:
            self._db.table(table).update(payload).eq("id", row["id"]).execute()
        except Exception:
            logger.warning("Could not record a failed sign-in", exc_info=settings.DEBUG)

    def _record_success(self, table: str, row_id: str) -> None:
        try:
            (
                self._db.table(table)
                .update({
                    "failed_attempts": 0,
                    "locked_until": None,
                    "last_login_at": datetime.now(timezone.utc).isoformat(),
                })
                .eq("id", row_id)
                .execute()
            )
        except Exception:
            logger.warning("Could not record a successful sign-in", exc_info=settings.DEBUG)

    @staticmethod
    def _assert_password_acceptable(password: str) -> None:
        """Apply the shared policy, naming whatever is missing.

        One module owns the rules so the API, the CLI, and this service cannot
        drift apart - a looser check in one of them would create accounts the
        others refuse.
        """
        problem = describe_failure(password)
        if problem:
            raise DocFlowError(problem)
