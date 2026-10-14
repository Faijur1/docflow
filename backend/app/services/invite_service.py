"""Inviting someone to a company account.

THE ACCOUNT IS CREATED LAST
---------------------------
Registration makes one owner. Everyone after that is invited, and the account
comes into existence only when the invitee has both chosen a password and
proved the mailbox is still theirs.

The order matters because `company_users.email` is globally unique. Creating
the row when the invite is sent would occupy that address whether or not
anyone accepted, permanently blocking a re-invite, and would leave an account
with a password somebody else chose.

TWO STEPS, TWO DIFFERENT PROOFS
-------------------------------
The link proves somebody opened an email that was sent to that address. The
OTP proves the mailbox is still theirs *at the moment a credential is
created*. The second is the one worth having, and it is what finally gives
`company_users.email_verified_at` a meaning.

WHAT IS DELIBERATELY NOT DISCLOSED
----------------------------------
Whether an address already has an account anywhere. Emails are unique across
the whole platform, so answering that question would tell one company who
works at another.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.core.config import settings
from app.core.exceptions import DocFlowError, NotFoundError
from app.core.hashing import hash_secret, normalize_email
from app.core.otp import (
    generate_consent_token,
    generate_otp,
    hash_consent_token,
    hash_otp,
    verify_otp,
)
from app.services.audit_service import AuditService
from app.services.notifications import NotificationSender

logger = logging.getLogger(__name__)


class InviteNotFoundError(NotFoundError):
    """One answer for expired, consumed, superseded and never-existed.

    Distinguishing them would tell whoever holds a guessed token whether it was
    ever real, and would tell an attacker which addresses have been invited.
    """

    message = "That invitation is no longer valid."


class InviteRoleError(DocFlowError):
    status_code = 400
    message = "That role cannot be granted by invitation."


class OtpRequiredError(DocFlowError):
    status_code = 409
    message = "Set a password first."


class OtpInvalidError(DocFlowError):
    status_code = 400
    message = "That code is not correct."


class OtpExpiredError(DocFlowError):
    status_code = 400
    message = "That code has expired. Ask for a new one."


class OtpAttemptsExhaustedError(DocFlowError):
    status_code = 429
    message = "Too many incorrect codes. Ask to be invited again."


# An invitation cannot make an owner. There is one, it is the person who
# registered the company, and transferring it is a different operation with
# different consequences.
class InviteAlreadyAcceptedError(DocFlowError):
    """They already have an account; withdrawing the invitation changes
    nothing, and an interface that reported success would be lying about
    access that still exists."""

    status_code = 409
    message = (
        "That invitation has already been accepted, so it cannot be "
        "withdrawn. Disable the account instead."
    )


class InviteNotOutstandingError(DocFlowError):
    status_code = 409
    message = "That invitation is no longer outstanding."


INVITABLE_ROLES = frozenset({"admin", "member"})


class InviteService:
    def __init__(
        self, db, audit: AuditService, notifier: NotificationSender
    ) -> None:
        self._db = db
        self._audit = audit
        self._notifier = notifier

    # =========================================================================
    # Creating
    # =========================================================================

    def revoke_invite(
        self,
        *,
        invite_id: UUID,
        company_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        request_id: str | None = None,
    ) -> dict:
        """Withdraw an outstanding invitation.

        WHY THIS IS NOT A DELETE
        -----------------------
        The row is invalidated, not removed. An invitation that was sent and
        then withdrawn is a thing that happened to somebody's address, and the
        company's own record of who it offered access to should keep saying so.

        WHY AN ACCEPTED INVITATION CANNOT BE REVOKED
        -------------------------------------------
        The account already exists. Invalidating the invitation would change
        nothing about that access while reading, in the interface, as though it
        had - so it is refused and the message says to disable the account
        instead.
        """
        invite = self._get_own_invite(invite_id, company_id)

        if invite.get("consumed_at"):
            raise InviteAlreadyAcceptedError()
        if invite.get("invalidated_at"):
            raise InviteNotOutstandingError()

        self._invalidate(str(invite_id), "revoked_by_admin")

        self._audit.record(
            actor_type=actor_type,
            actor_id=actor_id,
            action="invite.revoked",
            entity_type="company_user_invite",
            entity_id=str(invite_id),
            company_id=company_id,
            request_id=request_id,
            # Role, never the address - the same rule invite.created follows.
            metadata={"role": invite.get("role")},
        )

        logger.info("Invitation %s revoked at company %s", invite_id, company_id)
        return {**invite, "invalidated_at": datetime.now(timezone.utc).isoformat()}

    def _get_own_invite(self, invite_id: UUID, company_id: UUID) -> dict:
        rows = (
            self._db.table("company_user_invites")
            .select(
                "id,email,full_name,role,location_id,expires_at,created_at,"
                "password_set_at,consumed_at,invalidated_at,invalidation_reason"
            )
            .eq("id", str(invite_id))
            # Scoped on the read, so another company's invitation is not found
            # rather than refused: a 403 would confirm it exists.
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise InviteNotFoundError()
        return rows[0]

    def list_invites(self, company_id: UUID) -> list[dict]:
        """Invitations this company has issued, newest first.

        WHAT THIS MUST NEVER RETURN
        ---------------------------
        token_hash, otp_hash and password_hash. The first two are the
        credentials that let a stranger create an account against this
        invitation; the third is a person's password. None of them are read
        here at all, so the projection is the control rather than the
        response model.

        The STATUS is derived rather than stored, because the lifecycle lives
        across four columns and an admin needs one word for it.
        """
        rows = (
            self._db.table("company_user_invites")
            .select(
                "id,email,full_name,role,location_id,expires_at,created_at,"
                "password_set_at,consumed_at,invalidated_at,invalidation_reason"
            )
            .eq("company_id", str(company_id))
            .order("created_at", desc=True)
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
        now = datetime.now(timezone.utc).isoformat()

        return [
            {
                "id": r["id"],
                "email": r["email"],
                "full_name": r["full_name"],
                "role": r["role"],
                "location_id": r.get("location_id"),
                "location_name": names.get(str(r.get("location_id")))
                if r.get("location_id")
                else None,
                "expires_at": r["expires_at"],
                "created_at": r["created_at"],
                "status": self._status_of(r, now),
            }
            for r in rows
        ]

    @staticmethod
    def _status_of(row: dict, now: str) -> str:
        """One word for a lifecycle spread across four columns.

        Order matters. An accepted invitation whose expiry has since passed is
        accepted, not expired - reporting otherwise would suggest the account
        does not exist.
        """
        if row.get("consumed_at"):
            return "accepted"
        if row.get("invalidated_at"):
            return "cancelled"
        if str(row.get("expires_at") or "") <= now:
            return "expired"
        if row.get("password_set_at"):
            # Password set, waiting on the emailed code.
            return "awaiting_code"
        return "pending"

    def create_invite(
        self,
        *,
        company_id: UUID,
        email: str,
        full_name: str,
        role: str = "member",
        location_id: UUID | None = None,
        # WHO ACTED, for the audit trail: a user id or an API key id, and the
        # caller already knows which. Separate from invited_by because
        # audit_log describes credentials and invited_by describes people.
        # No defaults. "company_user" with no actor_id is the one pair
        # audit_log refuses outright, and a default that can produce it is a
        # trap - AuditService never raises, so the entry would simply be lost.
        actor_type: str,
        actor_id: UUID | None,
        # WHICH PERSON invited them, or None when a key did. Writing a key's
        # id here would put a value into a column meaning "colleague" that no
        # company_users row will ever match, and there is no foreign key to
        # object.
        invited_by: UUID | None = None,
        inviter_name: str | None = None,
        company_name: str | None = None,
        request_id: str | None = None,
    ) -> dict | None:
        """Invite someone. Returns the invite row, or None if none was created.

        None is not an error the caller reports differently. An address that
        already has an account produces no invite and the same response, because
        emails are unique platform-wide and saying "that person already has an
        account" would disclose that they work at another company.
        """
        if role not in INVITABLE_ROLES:
            raise InviteRoleError()

        normalized = normalize_email(email)

        if location_id is not None:
            self._assert_location_belongs(location_id, company_id)

        if self._email_already_has_an_account(normalized):
            # Logged so an operator can explain a "sent" invite that never
            # arrived; silent to the caller.
            logger.info(
                "Invite for an address that already has an account, company %s",
                company_id,
            )
            self._audit.record(
                actor_type=actor_type,
                actor_id=actor_id,
                action="invite.skipped_existing_account",
                entity_type="company_user_invite",
                company_id=company_id,
                request_id=request_id,
                outcome="failure",
                metadata={"reason": "address_in_use"},
            )
            return None

        # A second invitation supersedes the first. Two live links to one
        # address would both create the account, and only one of them is the
        # link the inviter remembers sending.
        self._invalidate_live_invites(normalized, "superseded_by_new_invite")

        plaintext, token_hash = generate_consent_token()
        expires_at = datetime.now(timezone.utc) + timedelta(
            hours=settings.INVITE_EXPIRE_HOURS
        )

        invite = (
            self._db.table("company_user_invites")
            .insert(
                {
                    "company_id": str(company_id),
                    "email": normalized,
                    "full_name": full_name.strip(),
                    "role": role,
                    "location_id": str(location_id) if location_id else None,
                    "invited_by": str(invited_by) if invited_by else None,
                    "token_hash": token_hash,
                    "expires_at": expires_at.isoformat(),
                }
            )
            .execute()
        ).data[0]

        try:
            self._notifier.send_invite(
                email=normalized,
                full_name=invite["full_name"],
                company_name=company_name or "your new employer",
                inviter_name=inviter_name,
                invite_url=f"{settings.INVITE_PORTAL_URL.rstrip('/')}/{plaintext}",
                expires_in_hours=settings.INVITE_EXPIRE_HOURS,
            )
        except Exception:
            # The invite is unusable without the link, and the link is in the
            # email. Invalidate rather than leave a row nobody can act on -
            # and raise, because the caller believing an invitation was sent
            # is exactly the D-3 failure.
            self._invalidate_live_invites(normalized, "delivery_failed")
            logger.exception("Could not deliver an invite for company %s", company_id)
            raise

        self._audit.record(
            actor_type=actor_type,
            actor_id=actor_id,
            action="invite.created",
            entity_type="company_user_invite",
            entity_id=invite["id"],
            company_id=company_id,
            request_id=request_id,
            # Role and branch, never the address: this is the company's own
            # record of who it granted access to, and the audit log is read by
            # people who do not need the invitee's contact details.
            metadata={"role": role, "located": location_id is not None},
        )

        logger.info("Invite %s created for company %s", invite["id"], company_id)
        return invite

    # =========================================================================
    # Accepting
    # =========================================================================

    def describe_invite(self, *, token: str) -> dict:
        """What the landing page needs: who invited them, and to what.

        Returns the company name and the invitee's own address - which they
        already know, and which lets them see the invitation was meant for
        them rather than forwarded.
        """
        invite = self._resolve(token)
        company = self._get_company(invite["company_id"])

        return {
            "email": invite["email"],
            "full_name": invite["full_name"],
            "company_name": company["legal_name"],
            "role": invite["role"],
            "expires_at": invite["expires_at"],
            # True once a password is set and the code has gone out, so a
            # reloaded page resumes at the right step.
            "awaiting_code": bool(invite.get("otp_hash")),
        }

    def set_password(self, *, token: str, password: str) -> dict:
        """Store the chosen password and send the confirmation code.

        The account still does not exist. Nothing here occupies the address.
        """
        from app.services.user_service import UserService

        invite = self._resolve(token)

        # The same policy a registration or a reset is held to, applied by the
        # same code rather than a second copy of the rules.
        UserService(self._db)._assert_password_acceptable(password)

        otp = generate_otp()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.OTP_EXPIRE_MINUTES
        )

        sends = int(invite.get("otp_sends") or 0) + 1
        if sends > settings.OTP_MAX_SENDS:
            self._invalidate(invite["id"], "otp_sends_exhausted")
            raise OtpAttemptsExhaustedError(
                "Too many codes requested. Ask to be invited again."
            )

        self._db.table("company_user_invites").update(
            {
                "password_hash": hash_secret(password),
                # Recorded separately from the hash, which acceptance discards.
                # The invariant worth keeping is that a password was chosen
                # before the invite could be consumed - not that the credential
                # is still lying around afterwards.
                "password_set_at": datetime.now(timezone.utc).isoformat(),
                "otp_hash": hash_otp(otp, invite["id"]),
                "otp_sent_at": datetime.now(timezone.utc).isoformat(),
                "otp_expires_at": expires_at.isoformat(),
                "otp_attempts": 0,
                "otp_sends": sends,
            }
        ).eq("id", invite["id"]).execute()

        self._notifier.send_otp(
            email=invite["email"],
            otp=otp,
            expires_in_minutes=settings.OTP_EXPIRE_MINUTES,
        )

        logger.info("Invite %s issued a confirmation code", invite["id"])
        return {"expires_in_minutes": settings.OTP_EXPIRE_MINUTES}

    def confirm(self, *, token: str, otp: str, request_id: str | None = None) -> dict:
        """Check the code and create the account, in that order.

        This is the only place a company user is created outside registration,
        and it happens once: the invite is consumed in the same breath, and the
        database refuses a second consumption.
        """
        from app.services.user_service import UserService

        invite = self._resolve(token)

        if not invite.get("otp_hash") or not invite.get("password_set_at"):
            raise OtpRequiredError()

        self._check_otp(invite, otp)

        users = UserService(self._db)
        try:
            user = users.create_company_user_with_hash(
                company_id=UUID(invite["company_id"]),
                email=invite["email"],
                full_name=invite["full_name"],
                password_hash=invite["password_hash"],
                role=invite["role"],
                location_id=invite.get("location_id"),
                email_verified=True,
            )
        except Exception:
            # Most likely the address was claimed between invitation and
            # acceptance. The invite stays live so the inviter can see it
            # unconsumed rather than the invitee seeing a success they did not
            # get.
            logger.exception("Could not create the user for invite %s", invite["id"])
            raise

        self._db.table("company_user_invites").update(
            {
                "consumed_at": datetime.now(timezone.utc).isoformat(),
                # The password now lives on the account. Keeping a second copy
                # here would retain a working credential for an account that
                # exists, on a row nothing needs any more.
                "password_hash": None,
                "otp_hash": None,
            }
        ).eq("id", invite["id"]).execute()

        self._audit.record(
            actor_type="company_user",
            actor_id=UUID(user["id"]),
            action="invite.accepted",
            entity_type="company_user",
            entity_id=user["id"],
            company_id=UUID(invite["company_id"]),
            request_id=request_id,
            metadata={"role": invite["role"]},
        )

        logger.info("Invite %s accepted; user %s created", invite["id"], user["id"])
        return user

    # =========================================================================
    # Internals
    # =========================================================================

    def _resolve(self, token: str) -> dict:
        """Find a live invite by its token, or refuse without saying why."""
        rows = (
            self._db.table("company_user_invites")
            .select("*")
            .eq("token_hash", hash_consent_token(token))
            .limit(1)
            .execute()
        ).data

        if not rows:
            raise InviteNotFoundError()

        invite = rows[0]
        if invite.get("consumed_at") or invite.get("invalidated_at"):
            raise InviteNotFoundError()
        if self._is_past(invite.get("expires_at")):
            raise InviteNotFoundError()

        return invite

    def _check_otp(self, invite: dict, otp: str) -> None:
        """Count attempts, and disable the invite at the limit.

        Permanently, not as a cooldown: a cooldown only slows an attacker
        working through a six-digit space rather than stopping them.
        """
        if self._is_past(invite.get("otp_expires_at")):
            raise OtpExpiredError()

        attempts = int(invite.get("otp_attempts") or 0)
        if attempts >= settings.OTP_MAX_ATTEMPTS:
            self._invalidate(invite["id"], "otp_attempts_exhausted")
            raise OtpAttemptsExhaustedError()

        if verify_otp(otp, invite["id"], invite["otp_hash"]):
            return

        attempts += 1
        self._db.table("company_user_invites").update(
            {"otp_attempts": attempts}
        ).eq("id", invite["id"]).execute()

        if attempts >= settings.OTP_MAX_ATTEMPTS:
            self._invalidate(invite["id"], "otp_attempts_exhausted")
            logger.warning(
                "Invite %s disabled after %s failed codes", invite["id"], attempts
            )
            raise OtpAttemptsExhaustedError()

        raise OtpInvalidError()

    def _email_already_has_an_account(self, email: str) -> bool:
        return bool(
            (
                self._db.table("company_users")
                .select("id")
                .eq("email", email)
                .limit(1)
                .execute()
            ).data
        )

    def _assert_location_belongs(self, location_id: UUID, company_id: UUID) -> None:
        """A branch from another company would scope this person to rows they
        may never see, and the mismatch would only surface as an empty queue."""
        rows = (
            self._db.table("company_locations")
            .select("id")
            .eq("id", str(location_id))
            .eq("company_id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Branch not found.")

    def _invalidate_live_invites(self, email: str, reason: str) -> None:
        live = (
            self._db.table("company_user_invites")
            .select("id")
            .eq("email", email)
            .is_("consumed_at", "null")
            .is_("invalidated_at", "null")
            .execute()
        ).data
        for row in live:
            self._invalidate(row["id"], reason)

    def _invalidate(self, invite_id: str, reason: str) -> None:
        self._db.table("company_user_invites").update(
            {
                "invalidated_at": datetime.now(timezone.utc).isoformat(),
                "invalidation_reason": reason[:100],
            }
        ).eq("id", invite_id).execute()

    def _get_company(self, company_id: str) -> dict:
        rows = (
            self._db.table("companies")
            .select("id,legal_name")
            .eq("id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise InviteNotFoundError()
        return rows[0]

    @staticmethod
    def _is_past(value: str | None) -> bool:
        """An unreadable timestamp counts as expired.

        On this path a value we cannot interpret must not be treated as
        permission.
        """
        if not value:
            return True
        try:
            moment = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return True
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment <= datetime.now(timezone.utc)
