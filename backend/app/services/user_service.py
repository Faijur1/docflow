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
    }),
    "admin": frozenset({
        "transfers:read", "transfers:write", "consents:read", "consents:write",
        "employees:read", "employees:write", "audit:read", "keys:manage",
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

        return AuthenticatedUser(
            id=UUID(row["id"]),
            email=row["email"],
            full_name=row["full_name"],
            role=row["role"],
            company_id=UUID(company[0]["id"]),
            company_status=company[0]["status"],
            company_name=company[0]["legal_name"],
        )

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
            .select("id,company_id,email,full_name,role,disabled_at")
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
            .select("id,email,full_name,disabled_at")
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
        """Length over composition rules.

        Character-class requirements push people towards predictable
        substitutions; length is what actually costs an attacker. 12 characters
        is the floor, with a ceiling so a very long input cannot be used to make
        hashing expensive.
        """
        if len(password) < 12:
            raise DocFlowError("Choose a password of at least 12 characters.")
        if len(password) > 256:
            raise DocFlowError("Passwords must be 256 characters or fewer.")
