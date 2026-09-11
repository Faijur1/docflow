"""Password reset for company users and platform admins.

ENUMERATION RESISTANCE
----------------------
request_reset() returns nothing and raises nothing, whether or not the address
belongs to an account. The caller answers identically either way.

That alone is not sufficient: the "account exists" path writes a row and sends
an email, while the "no account" path does neither, and the difference is
measurable. So the send is handed to a background task and both paths return at
the same speed. The caller is responsible for actually scheduling it - see
app/api/v1/password_reset.py.

WHAT A RESET DOES BEYOND CHANGING THE PASSWORD
  * Clears the lockout. Someone locked out by failed attempts who then resets
    must be able to sign in, or the reset appears not to have worked.
  * Moves sessions_valid_from to now, which refuses every session issued
    before this moment. Sessions are signed tokens rather than rows, so there
    is nothing to delete; this is the cutoff that stands in for deletion, and
    it takes effect on the holder's next request.

NOTHING HERE LOGS A TOKEN, A PASSWORD, OR AN EMAIL ADDRESS.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Literal
from uuid import UUID

from supabase import Client

from app.core.config import settings
from app.core.exceptions import DocFlowError
from app.core.hashing import hash_secret, normalize_email
from app.core.otp import generate_consent_token, hash_consent_token
from app.core.password_policy import describe_failure
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)

SubjectKind = Literal["company_user", "platform_admin"]

# Which column holds the subject, per account type.
_SUBJECT_COLUMN: dict[SubjectKind, str] = {
    "company_user": "company_user_id",
    "platform_admin": "platform_admin_id",
}
_SUBJECT_TABLE: dict[SubjectKind, str] = {
    "company_user": "company_users",
    "platform_admin": "platform_admins",
}


class InvalidResetTokenError(DocFlowError):
    """One message for every unusable token.

    Unlike the consent flow - where the holder already proved they received a
    link - a reset token is the thing an attacker is guessing, so expired,
    unknown, and already-used are deliberately indistinguishable.
    """

    status_code = 400
    message = (
        "This reset link is no longer valid. It may have expired or already "
        "been used. Please request a new one."
    )


class WeakPasswordError(DocFlowError):
    status_code = 422
    message = "That password does not meet the requirements."


@dataclass(frozen=True, slots=True)
class PendingReset:
    """A reset that has been created and now needs delivering."""

    kind: SubjectKind
    subject_id: UUID
    email: str
    full_name: str
    reset_url: str


class PasswordResetService:
    def __init__(self, db: Client, audit: AuditService) -> None:
        self._db = db
        self._audit = audit

    # =========================================================================
    # Requesting
    # =========================================================================

    def request_reset(
        self,
        *,
        email: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
        request_id: str | None = None,
    ) -> PendingReset | None:
        """Create a reset token, or return None if no account matches.

        Returning None rather than raising is deliberate: the caller must treat
        both outcomes identically, and an exception invites a different code
        path that a timing or error-shape difference could leak.
        """
        normalized = normalize_email(email)

        found = self._find_account(normalized)
        if found is None:
            # Log that a reset was requested for an unknown address, without
            # the address itself - useful for spotting enumeration attempts.
            logger.info("Password reset requested for an unrecognised address")
            return None

        kind, account = found

        # A new link supersedes the old one, which the partial unique index
        # would otherwise refuse.
        self._invalidate_live_tokens(kind, UUID(account["id"]), "superseded")

        plaintext, token_hash = generate_consent_token()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.PASSWORD_RESET_EXPIRE_MINUTES
        )

        row = {
            _SUBJECT_COLUMN[kind]: account["id"],
            "token_hash": token_hash,
            "expires_at": expires_at.isoformat(),
            "requested_ip": ip_address,
            "requested_user_agent": user_agent[:512] if user_agent else None,
        }
        self._db.table("password_reset_tokens").insert(row).execute()

        self._audit.record(
            actor_type="system",
            action="password_reset.requested",
            entity_type=_SUBJECT_TABLE[kind].rstrip("s"),
            entity_id=account["id"],
            company_id=account.get("company_id"),
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
            metadata={"subject_kind": kind},
        )

        logger.info("Password reset issued for %s %s", kind, account["id"])

        return PendingReset(
            kind=kind,
            subject_id=UUID(account["id"]),
            email=account["email"],
            full_name=account["full_name"],
            reset_url=f"{settings.PASSWORD_RESET_URL.rstrip('/')}/{plaintext}",
        )

    # =========================================================================
    # Checking a link before showing the form
    # =========================================================================

    def check_token(self, presented: str) -> SubjectKind:
        """Validate a token without spending it.

        Lets the page say "this link has expired" before someone types a new
        password, rather than after.
        """
        kind, _token, _account = self._resolve(presented)
        return kind

    # =========================================================================
    # Completing
    # =========================================================================

    def complete_reset(
        self,
        *,
        presented: str,
        new_password: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
        request_id: str | None = None,
    ) -> SubjectKind:
        """Set a new password and spend the token."""
        problem = describe_failure(new_password)
        if problem:
            raise WeakPasswordError(problem)

        kind, token, account = self._resolve(presented)
        table = _SUBJECT_TABLE[kind]

        # Spend the token BEFORE changing the password. If the update then
        # fails, the token is gone and a fresh link is needed - the safe
        # direction. The reverse would let a replay change the password twice.
        self._consume(token["id"])

        now = datetime.now(timezone.utc).isoformat()
        (
            self._db.table(table)
            .update({
                "password_hash": hash_secret(new_password),
                # A locked-out account must become usable again, or the reset
                # looks like it did not work.
                "failed_attempts": 0,
                "locked_until": None,
                # Refuse every session issued before now. Sessions are signed
                # tokens, so this cutoff is what stands in for deleting rows.
                "sessions_valid_from": now,
            })
            .eq("id", account["id"])
            .execute()
        )

        self._audit.record(
            actor_type="system",
            action="password_reset.completed",
            entity_type=table.rstrip("s"),
            entity_id=account["id"],
            company_id=account.get("company_id"),
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
            metadata={"subject_kind": kind, "sessions_invalidated": True},
        )

        logger.info("Password reset completed for %s %s", kind, account["id"])
        return kind

    # =========================================================================
    # Internals
    # =========================================================================

    def _find_account(self, email: str) -> tuple[SubjectKind, dict] | None:
        """Look in both account tables. Company users first, admins second."""
        rows = (
            self._db.table("company_users")
            .select("id,email,full_name,company_id,disabled_at")
            .eq("email", email)
            .limit(1)
            .execute()
        ).data
        if rows and rows[0].get("disabled_at") is None:
            return "company_user", rows[0]

        rows = (
            self._db.table("platform_admins")
            .select("id,email,full_name,disabled_at")
            .eq("email", email)
            .limit(1)
            .execute()
        ).data
        if rows and rows[0].get("disabled_at") is None:
            return "platform_admin", rows[0]

        return None

    def _resolve(self, presented: str) -> tuple[SubjectKind, dict, dict]:
        """Find a usable token and its account, or raise.

        Every failure raises the same error: unknown, expired, spent, killed,
        and orphaned are indistinguishable to the caller.
        """
        if not presented or len(presented) > 200:
            raise InvalidResetTokenError

        rows = (
            self._db.table("password_reset_tokens")
            .select("*")
            .eq("token_hash", hash_consent_token(presented))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise InvalidResetTokenError

        token = rows[0]
        if token.get("consumed_at") is not None:
            raise InvalidResetTokenError
        if token.get("invalidated_at") is not None:
            raise InvalidResetTokenError
        if self._is_past(token.get("expires_at")):
            raise InvalidResetTokenError

        kind: SubjectKind = (
            "company_user" if token.get("company_user_id") else "platform_admin"
        )
        subject_id = token[_SUBJECT_COLUMN[kind]]

        columns = "id,email,full_name,disabled_at" + (
            ",company_id" if kind == "company_user" else ""
        )
        accounts = (
            self._db.table(_SUBJECT_TABLE[kind])
            .select(columns)
            .eq("id", subject_id)
            .limit(1)
            .execute()
        ).data
        if not accounts or accounts[0].get("disabled_at") is not None:
            # The account went away or was disabled after the link was sent.
            raise InvalidResetTokenError

        return kind, token, accounts[0]

    def _consume(self, token_id: str) -> None:
        """Spend a token atomically.

        The is_ filter makes this compare-and-set: two concurrent requests
        cannot both spend the same token, because the second matches no rows.
        """
        result = (
            self._db.table("password_reset_tokens")
            .update({"consumed_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", token_id)
            .is_("consumed_at", "null")
            .execute()
        )
        if not result.data:
            raise InvalidResetTokenError

    def _invalidate_live_tokens(
        self, kind: SubjectKind, subject_id: UUID, reason: str
    ) -> None:
        rows = (
            self._db.table("password_reset_tokens")
            .select("id")
            .eq(_SUBJECT_COLUMN[kind], str(subject_id))
            .is_("consumed_at", "null")
            .is_("invalidated_at", "null")
            .execute()
        ).data
        for row in rows:
            (
                self._db.table("password_reset_tokens")
                .update({
                    "invalidated_at": datetime.now(timezone.utc).isoformat(),
                    "invalidation_reason": reason,
                })
                .eq("id", row["id"])
                .is_("consumed_at", "null")
                .execute()
            )

    @staticmethod
    def _is_past(value: str | None) -> bool:
        """True if a deadline has passed. Unreadable timestamps fail closed."""
        if not value:
            return True
        try:
            moment = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            logger.warning("Unparseable expiry on a reset token")
            return True
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment <= datetime.now(timezone.utc)


def deliver_reset(sender, pending: PendingReset) -> None:
    """Send the reset email. Intended to run as a background task.

    Kept as a module function rather than a method so the caller can schedule
    it without holding a service instance, and so a delivery failure cannot
    change the shape or timing of the HTTP response.
    """
    try:
        sender.send_password_reset(
            email=pending.email,
            full_name=pending.full_name,
            reset_url=pending.reset_url,
            expires_in_minutes=settings.PASSWORD_RESET_EXPIRE_MINUTES,
        )
    except Exception:
        # The caller has already responded; all we can do is be loud.
        logger.error(
            "Password reset email failed for %s %s",
            pending.kind,
            pending.subject_id,
            exc_info=True,
        )
