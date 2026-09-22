"""Consent service: token issuance, OTP verification, and consent recording.

FAIL-CLOSED PRINCIPLE
---------------------
Every ambiguous condition in this module resolves to refusal. An unparseable
timestamp is treated as expired. A missing company is treated as unauthorised.
An OTP that cannot be checked is treated as wrong. Consent is a legal
assertion: producing one we cannot fully justify is worse than producing none.

LOGGING RULE
------------
No OTP, consent token, or employee contact detail may appear in a log line.
Log the consent_token_id and transfer_id instead - both are opaque identifiers
that are useless without database access.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from supabase import Client

from app.core.config import settings
from app.core.exceptions import ConsentRequiredError, DocFlowError, NotFoundError
from app.core.hashing import email_blind_index
from app.core.otp import (
    generate_consent_token,
    generate_otp,
    hash_consent_token,
    hash_otp,
    mask_email,
    mask_phone,
    verify_otp,
)
from app.core.rate_limit import RateLimitExceeded
from app.services.audit_service import AuditService
from app.services.document_custody import REASON_WITHDRAWN, purge_transfer_documents
from app.services.consent_notice import (
    CURRENT_NOTICE_VERSION,
    DEFAULT_LANGUAGE,
    NoticeContext,
    permits_platform_custody,
    render_notice,
)
from app.services.notifications import NotificationSender

logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# Errors
# -----------------------------------------------------------------------------
# The employee-facing errors are intentionally distinguishable from each other:
# unlike API-key authentication, there is no enumeration risk here (the caller
# already holds a valid token) and an employee who cannot tell "expired" from
# "wrong code" cannot complete a legitimate flow.


class InvalidConsentTokenError(DocFlowError):
    status_code = 404
    message = "This consent link is not valid."


class ConsentTokenExpiredError(DocFlowError):
    status_code = 410
    message = "This consent link has expired. Please ask for a new one."


class ConsentTokenConsumedError(DocFlowError):
    status_code = 409
    message = "This consent request has already been answered."


class OtpRequiredError(DocFlowError):
    status_code = 400
    message = "Request a one-time password before confirming."


class OtpExpiredError(DocFlowError):
    status_code = 400
    message = "That one-time password has expired. Please request a new one."


class OtpInvalidError(DocFlowError):
    status_code = 400
    message = "That one-time password is incorrect."


class OtpAttemptsExhaustedError(DocFlowError):
    status_code = 429
    message = (
        "Too many incorrect attempts. This consent link has been disabled for "
        "your protection. Please ask your employer to send a new request."
    )


class OtpSendLimitError(DocFlowError):
    status_code = 429
    message = "Too many one-time passwords requested. Please try again later."


class ConsentScopeError(DocFlowError):
    status_code = 400
    message = "You cannot approve documents that were not requested."


class TransferStateError(DocFlowError):
    status_code = 409
    message = "This transfer is not awaiting consent."


@dataclass(frozen=True, slots=True)
class DecisionResult:
    """Outcome of an employee's decision.

    A decline carries no consent record - there is nothing to evidence - but the
    caller still needs the transfer id to respond, so both cases return this.
    """

    transfer_id: UUID
    declined: bool
    consent: dict | None = None


@dataclass(frozen=True, slots=True)
class ResolvedToken:
    """A validated consent token together with the rows it points at."""

    token: dict
    transfer: dict
    employee: dict
    from_company: dict
    to_company: dict


class ConsentService:
    def __init__(
        self,
        db: Client,
        audit: AuditService,
        notifier: NotificationSender,
    ) -> None:
        self._db = db
        self._audit = audit
        self._notifier = notifier

    # -------------------------------------------------------------------------
    # Step 1 - the company requests consent
    # -------------------------------------------------------------------------

    def create_consent_request(
        self,
        *,
        transfer_id: UUID,
        requesting_company_id: UUID,
        channel: str = "email",
        actor_id: UUID | None = None,
        request_id: str | None = None,
    ) -> tuple[dict, str]:
        """Issue a consent token for a transfer and notify the employee.

        Returns (token_row, plaintext_token). The plaintext goes into the link
        emailed to the employee and is returned here only so the caller can
        build that link - it is never persisted and never returned over the API.
        """
        transfer = self._get_transfer(transfer_id)

        # Tenant check: only a party to the transfer may drive it. A stranger
        # gets 404, not 403, so the transfer's existence is not confirmed.
        if str(requesting_company_id) not in {
            transfer["from_company_id"],
            transfer["to_company_id"],
        }:
            logger.warning(
                "Company %s attempted to request consent on transfer %s",
                requesting_company_id,
                transfer_id,
            )
            raise NotFoundError("Transfer not found.")

        # Consent may only be sought while the transfer is awaiting it.
        if transfer["status"] not in ("requested", "consent_pending"):
            raise TransferStateError(
                f"Consent cannot be requested for a transfer that is "
                f"'{transfer['status']}'."
            )

        self._enforce_request_budget(transfer_id)

        employee = self._get_employee(transfer["employee_ref_id"])

        # Invalidate any live token for this transfer. The partial unique index
        # on consent_tokens would reject the insert otherwise, and leaving two
        # live links for one decision would be its own problem.
        self._invalidate_live_tokens(
            transfer_id=transfer_id, purpose="grant", reason="superseded_by_new_request"
        )

        plaintext, token_hash = generate_consent_token()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.CONSENT_TOKEN_EXPIRE_MINUTES
        )

        result = (
            self._db.table("consent_tokens")
            .insert(
                {
                    "transfer_id": str(transfer_id),
                    "employee_ref_id": transfer["employee_ref_id"],
                    "purpose": "grant",
                    "token_hash": token_hash,
                    "expires_at": expires_at.isoformat(),
                }
            )
            .execute()
        )
        token_row = result.data[0]

        # Move the transfer to consent_pending if it is not already there.
        if transfer["status"] == "requested":
            self._update_transfer_status(
                transfer_id,
                "consent_pending",
                extra={"consent_expires_at": expires_at.isoformat()},
            )

        consent_url = f"{settings.CONSENT_PORTAL_URL}/{plaintext}"
        try:
            self._notifier.send_consent_request(
                email=employee["email"],
                employee_name=employee["full_name"],
                consent_url=consent_url,
                from_company=self._get_company(transfer["from_company_id"])[
                    "legal_name"
                ],
                to_company=self._get_company(transfer["to_company_id"])["legal_name"],
            )
        except Exception:
            # Delivery failure must not leave a live token nobody can use.
            logger.exception(
                "Consent notification failed; invalidating token %s", token_row["id"]
            )
            self._invalidate_token(token_row["id"], "notification_failed")
            raise

        self._audit.record(
            actor_type="company_user",
            actor_id=actor_id,
            action="consent.requested",
            entity_type="consent_token",
            entity_id=token_row["id"],
            company_id=requesting_company_id,
            transfer_id=transfer_id,
            request_id=request_id,
            metadata={"channel": channel},
        )

        logger.info(
            "Issued consent token %s for transfer %s", token_row["id"], transfer_id
        )
        return token_row, plaintext

    # -------------------------------------------------------------------------
    # Step 2 - the employee opens the link
    # -------------------------------------------------------------------------

    def get_notice(self, presented_token: str) -> tuple[ResolvedToken, str, str]:
        """Return the consent notice for a valid token.

        Deliberately requires no OTP: the employee must be able to read what is
        being asked of them before being asked to prove who they are.
        """
        resolved = self._resolve_token(presented_token)

        notice = render_notice(
            NoticeContext(
                employee_name=resolved.employee["full_name"],
                from_company=resolved.from_company["legal_name"],
                to_company=resolved.to_company["legal_name"],
                document_types=tuple(resolved.transfer["requested_documents"]),
                validity_days=settings.CONSENT_VALIDITY_DAYS,
                file_retention_days=settings.UPLOAD_FILE_RETENTION_DAYS,
            ),
            version=CURRENT_NOTICE_VERSION,
        )
        return resolved, notice, CURRENT_NOTICE_VERSION

    # -------------------------------------------------------------------------
    # Step 3 - send an OTP
    # -------------------------------------------------------------------------

    def send_otp(self, presented_token: str) -> tuple[str, datetime, int]:
        """Generate and deliver an OTP. Returns (masked_destination, expiry, remaining)."""
        resolved = self._resolve_token(presented_token)
        token = resolved.token

        sends = int(token.get("otp_sends") or 0)
        if sends >= settings.OTP_MAX_SENDS:
            logger.info("OTP send limit reached for token %s", token["id"])
            raise OtpSendLimitError

        otp = generate_otp()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.OTP_EXPIRE_MINUTES
        )

        # Store the HMAC, never the OTP. Issuing a new OTP also resets the
        # attempt counter: attempts are per-OTP, not per-token, or a legitimate
        # employee who mistypes twice would be locked out of a fresh code.
        (
            self._db.table("consent_tokens")
            .update(
                {
                    "otp_hash": hash_otp(otp, token["id"]),
                    "otp_channel": "email",
                    "otp_sent_at": datetime.now(timezone.utc).isoformat(),
                    "otp_expires_at": expires_at.isoformat(),
                    "otp_attempts": 0,
                    "otp_sends": sends + 1,
                }
            )
            .eq("id", token["id"])
            .execute()
        )

        try:
            self._notifier.send_otp(
                email=resolved.employee["email"],
                otp=otp,
                expires_in_minutes=settings.OTP_EXPIRE_MINUTES,
            )
        except Exception:
            # Delivery failed, so this attempt must not count against the
            # employee's send budget. Without this, three failed deliveries
            # would exhaust OTP_MAX_SENDS and lock out someone who never
            # received a single message.
            (
                self._db.table("consent_tokens")
                .update({"otp_sends": sends})
                .eq("id", token["id"])
                .execute()
            )
            logger.warning(
                "OTP delivery failed for token %s; send budget restored",
                token["id"],
            )
            raise
        # `otp` goes out of scope here and is never written anywhere else.

        self._audit.record(
            actor_type="employee",
            actor_id=resolved.employee["id"],
            action="consent.otp_sent",
            entity_type="consent_token",
            entity_id=token["id"],
            transfer_id=token["transfer_id"],
            metadata={"channel": "email", "send_number": sends + 1},
        )

        destination = mask_email(resolved.employee["email"])
        return destination, expires_at, settings.OTP_MAX_SENDS - (sends + 1)

    # -------------------------------------------------------------------------
    # Step 4 - the employee decides
    # -------------------------------------------------------------------------

    def record_decision(
        self,
        *,
        presented_token: str,
        otp: str,
        decision: str,
        scope_documents: list[str] | None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        request_id: str | None = None,
    ) -> DecisionResult:
        """Verify the OTP and record the employee's decision.

        A grant or withdrawal produces an immutable consents row. A decline
        produces none - there is no consent to evidence - but is audited and
        closes the transfer.
        """
        resolved = self._resolve_token(presented_token)
        token = resolved.token

        self._verify_otp_or_fail(token, otp, resolved)

        purpose = token["purpose"]

        if decision == "decline":
            return self._handle_decline(resolved, ip_address, user_agent, request_id)

        scope = self._validate_scope(scope_documents, resolved, purpose)

        # Consume the token BEFORE writing consent. If the write then fails the
        # token is spent and the employee must be sent a fresh request - the
        # safe direction. The reverse order would allow a replayed request to
        # produce two consent records.
        self._consume_token(token["id"])

        if purpose == "withdrawal":
            consent_row = self._insert_withdrawal(
                resolved, scope, ip_address, user_agent
            )
            self._handle_post_withdrawal(resolved)
        else:
            consent_row = self._insert_grant(resolved, scope, ip_address, user_agent)
            self._update_transfer_status(
                UUID(resolved.transfer["id"]),
                "consented",
                extra={"consented_at": datetime.now(timezone.utc).isoformat()},
            )

        self._audit.record(
            actor_type="employee",
            actor_id=resolved.employee["id"],
            action=f"consent.{'withdrawn' if purpose == 'withdrawal' else 'granted'}",
            entity_type="consent",
            entity_id=consent_row["id"],
            company_id=resolved.transfer["to_company_id"],
            transfer_id=resolved.transfer["id"],
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
            metadata={
                "scope_documents": scope,
                "notice_version": consent_row.get("consent_text_version"),
            },
        )

        logger.info(
            "Recorded consent %s (%s) for transfer %s",
            consent_row["id"],
            purpose,
            resolved.transfer["id"],
        )
        return DecisionResult(
            transfer_id=UUID(resolved.transfer["id"]),
            declined=False,
            consent=consent_row,
        )

    # -------------------------------------------------------------------------
    # Withdrawal initiation
    # -------------------------------------------------------------------------

    def create_withdrawal_request(
        self, *, transfer_id: UUID, email: str, request_id: str | None = None
    ) -> tuple[dict, str]:
        """Start a withdrawal. Employee-initiated, no company involvement.

        DPDP s.6(6) requires withdrawal to be as easy as granting, so this uses
        the same token-plus-OTP machinery and no extra hurdles.
        """
        # EVERY REFUSAL BELOW IS LOGGED.
        #
        # The caller is told the same thing whichever one fires, and the portal
        # reports it identically to success - deliberately, because anything
        # else turns this form into an oracle for probing which references
        # exist and which address belongs to them.
        #
        # But that neutrality is owed to the CALLER, not to the operator. With
        # nothing recorded, a withdrawal that was attempted and refused is
        # indistinguishable from one that was never attempted, so "did someone
        # try to withdraw?" has no answer - and for a right the DPDP requires
        # to be as easy as granting, that is the question most worth being able
        # to answer. Reasons only; no address, no token, no link.
        try:
            transfer = self._get_transfer(transfer_id)
        except NotFoundError:
            logger.info(
                "Withdrawal refused: no transfer %s", transfer_id
            )
            raise

        employee = self._get_employee(transfer["employee_ref_id"])

        # Match on the blind index, never on the plaintext address.
        if employee["email_hash"] != email_blind_index(email):
            # Same error as an unknown transfer: a mismatch must not reveal
            # whether the transfer exists or which address it belongs to.
            logger.info(
                "Withdrawal refused: email does not match transfer %s",
                transfer_id,
            )
            raise NotFoundError("No matching consent was found.")

        if not self._has_active_consent(transfer_id):
            # Reached by asking to withdraw something never granted, or already
            # withdrawn. Worth recording either way: the second is someone
            # trying twice, which is a sign the first withdrawal did not look
            # like it worked.
            logger.info(
                "Withdrawal refused: no active consent on transfer %s",
                transfer_id,
            )
            raise ConsentRequiredError("There is no active consent to withdraw.")

        self._invalidate_live_tokens(
            transfer_id=transfer_id,
            purpose="withdrawal",
            reason="superseded_by_new_request",
        )

        plaintext, token_hash = generate_consent_token()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.CONSENT_TOKEN_EXPIRE_MINUTES
        )

        result = (
            self._db.table("consent_tokens")
            .insert(
                {
                    "transfer_id": str(transfer_id),
                    "employee_ref_id": transfer["employee_ref_id"],
                    "purpose": "withdrawal",
                    "token_hash": token_hash,
                    "expires_at": expires_at.isoformat(),
                }
            )
            .execute()
        )
        token_row = result.data[0]

        # Send the link. Without this the token is minted and immediately
        # unreachable: the response deliberately carries no token, so nothing
        # and nobody can complete the withdrawal. That was the state of this
        # method until now - the endpoint answered 201, the portal said "check
        # your email", and no email existed. DPDP s.6(6) requires withdrawal to
        # be as easy as granting, and the consent notice promises it in those
        # words, so an unsendable link is a broken promise rather than a gap.
        consent_url = f"{settings.CONSENT_PORTAL_URL}/{plaintext}"
        try:
            self._notifier.send_withdrawal_request(
                email=employee["email"],
                employee_name=employee["full_name"],
                consent_url=consent_url,
                from_company=self._get_company(transfer["from_company_id"])[
                    "legal_name"
                ],
                to_company=self._get_company(transfer["to_company_id"])["legal_name"],
            )
        except Exception:
            # The token stays valid: a delivery failure is not a reason to make
            # withdrawal harder, and a retry reuses this machinery. Logged
            # without the address or the link.
            logger.exception(
                "Could not deliver the withdrawal link for transfer %s", transfer_id
            )
            raise

        self._audit.record(
            actor_type="employee",
            actor_id=employee["id"],
            action="consent.withdrawal_requested",
            entity_type="consent_token",
            entity_id=token_row["id"],
            transfer_id=transfer_id,
            request_id=request_id,
        )
        return token_row, plaintext

    # -------------------------------------------------------------------------
    # Company-facing status
    # -------------------------------------------------------------------------

    def get_consent_status(
        self, *, transfer_id: UUID, requesting_company_id: UUID
    ) -> dict:
        """Consent state for a transfer, for a company party to it."""
        transfer = self._get_transfer(transfer_id)
        if str(requesting_company_id) not in {
            transfer["from_company_id"],
            transfer["to_company_id"],
        }:
            raise NotFoundError("Transfer not found.")

        rows = (
            self._db.table("consents")
            .select("id,kind,scope_documents,granted_at,expires_at,supersedes_id")
            .eq("transfer_id", str(transfer_id))
            .execute()
        ).data

        grant = next((r for r in rows if r["kind"] == "grant"), None)
        withdrawal = next((r for r in rows if r["kind"] == "withdrawal"), None)

        return {
            "transfer_id": transfer_id,
            "has_active_consent": self._has_active_consent(transfer_id),
            "consent_id": grant["id"] if grant else None,
            "kind": grant["kind"] if grant else None,
            "scope_documents": grant["scope_documents"] if grant else [],
            "granted_at": grant["granted_at"] if grant else None,
            "expires_at": grant["expires_at"] if grant else None,
            "withdrawn_at": withdrawal["granted_at"] if withdrawal else None,
        }

    # =========================================================================
    # Internals
    # =========================================================================

    def _resolve_token(self, presented_token: str) -> ResolvedToken:
        """Look up and validate a token, or raise. Never returns a stale token."""
        if not presented_token or len(presented_token) > 200:
            raise InvalidConsentTokenError

        # Look up by hash: the plaintext token is never stored, so an attacker
        # with database access still cannot forge a working link.
        rows = (
            self._db.table("consent_tokens")
            .select("*")
            .eq("token_hash", hash_consent_token(presented_token))
            .limit(1)
            .execute()
        ).data

        if not rows:
            raise InvalidConsentTokenError

        token = rows[0]

        if token.get("consumed_at") is not None:
            raise ConsentTokenConsumedError
        if token.get("invalidated_at") is not None:
            raise InvalidConsentTokenError
        if self._is_past(token.get("expires_at"), default_when_unparseable=True):
            raise ConsentTokenExpiredError

        transfer = self._get_transfer(UUID(token["transfer_id"]))
        employee = self._get_employee(token["employee_ref_id"])

        return ResolvedToken(
            token=token,
            transfer=transfer,
            employee=employee,
            from_company=self._get_company(transfer["from_company_id"]),
            to_company=self._get_company(transfer["to_company_id"]),
        )

    def _verify_otp_or_fail(
        self, token: dict, otp: str, resolved: ResolvedToken
    ) -> None:
        """Check the OTP, counting attempts and killing the token at the limit."""
        if not token.get("otp_hash"):
            raise OtpRequiredError

        if self._is_past(token.get("otp_expires_at"), default_when_unparseable=True):
            raise OtpExpiredError

        attempts = int(token.get("otp_attempts") or 0)
        if attempts >= settings.OTP_MAX_ATTEMPTS:
            self._invalidate_token(token["id"], "otp_attempts_exhausted")
            raise OtpAttemptsExhaustedError

        if verify_otp(otp, token["id"], token["otp_hash"]):
            return

        # Wrong code: count the attempt, and permanently disable the token at
        # the limit. Permanent, not a cooldown - a cooldown would simply slow an
        # attacker working through a 10^6 space rather than stopping them.
        attempts += 1
        (
            self._db.table("consent_tokens")
            .update({"otp_attempts": attempts})
            .eq("id", token["id"])
            .execute()
        )

        self._audit.record(
            actor_type="employee",
            actor_id=resolved.employee["id"],
            action="consent.otp_failed",
            entity_type="consent_token",
            entity_id=token["id"],
            transfer_id=token["transfer_id"],
            outcome="failure",
            metadata={"attempt": attempts},
        )

        if attempts >= settings.OTP_MAX_ATTEMPTS:
            self._invalidate_token(token["id"], "otp_attempts_exhausted")
            logger.warning(
                "Consent token %s disabled after %s failed OTP attempts",
                token["id"],
                attempts,
            )
            raise OtpAttemptsExhaustedError

        raise OtpInvalidError

    def _validate_scope(
        self, scope_documents: list[str] | None, resolved: ResolvedToken, purpose: str
    ) -> list[str]:
        """Consent may narrow the request but never widen it."""
        requested = list(resolved.transfer["requested_documents"])

        if purpose == "withdrawal":
            # A withdrawal covers whatever the grant covered - the employee is
            # not asked to restate a scope in order to revoke it.
            grant = self._get_active_grant(UUID(resolved.transfer["id"]))
            if grant is None:
                raise ConsentRequiredError("There is no active consent to withdraw.")
            return list(grant["scope_documents"])

        if scope_documents is None:
            # Silence is not consent: an absent selection is not treated as
            # agreeing to everything.
            raise ConsentScopeError("Select which documents you agree to share.")

        extra = set(scope_documents) - set(requested)
        if extra:
            logger.warning(
                "Consent scope exceeded request on transfer %s",
                resolved.transfer["id"],
            )
            raise ConsentScopeError(
                "You cannot approve documents that were not requested."
            )

        return sorted(scope_documents)

    def _insert_grant(
        self,
        resolved: ResolvedToken,
        scope: list[str],
        ip_address: str | None,
        user_agent: str | None,
    ) -> dict:
        """Write the immutable consent record, snapshotting the notice."""
        notice = render_notice(
            NoticeContext(
                employee_name=resolved.employee["full_name"],
                from_company=resolved.from_company["legal_name"],
                to_company=resolved.to_company["legal_name"],
                document_types=tuple(resolved.transfer["requested_documents"]),
                validity_days=settings.CONSENT_VALIDITY_DAYS,
                file_retention_days=settings.UPLOAD_FILE_RETENTION_DAYS,
            ),
            version=CURRENT_NOTICE_VERSION,
        )

        now = datetime.now(timezone.utc)
        result = (
            self._db.table("consents")
            .insert(
                {
                    "transfer_id": resolved.transfer["id"],
                    "employee_ref_id": resolved.employee["id"],
                    "kind": "grant",
                    "scope_documents": scope,
                    "granted_to_company_id": resolved.transfer["to_company_id"],
                    "consent_text_version": CURRENT_NOTICE_VERSION,
                    # The exact words shown, kept verbatim as evidence.
                    "consent_text": notice,
                    "consent_language": DEFAULT_LANGUAGE,
                    "verification_method": "email_otp",
                    "verified_at": now.isoformat(),
                    "ip_address": ip_address,
                    "user_agent": user_agent[:512] if user_agent else None,
                    "granted_at": now.isoformat(),
                    "expires_at": (
                        now + timedelta(days=settings.CONSENT_VALIDITY_DAYS)
                    ).isoformat(),
                }
            )
            .execute()
        )
        return result.data[0]

    def _insert_withdrawal(
        self,
        resolved: ResolvedToken,
        scope: list[str],
        ip_address: str | None,
        user_agent: str | None,
    ) -> dict:
        """Record a withdrawal as a NEW row superseding the grant.

        The grant is never updated or deleted - that is the whole point of the
        append-only design. Effective consent is computed from the pair.
        """
        grant = self._get_active_grant(UUID(resolved.transfer["id"]))
        if grant is None:
            raise ConsentRequiredError("There is no active consent to withdraw.")

        notice = render_notice(
            NoticeContext(
                employee_name=resolved.employee["full_name"],
                from_company=resolved.from_company["legal_name"],
                to_company=resolved.to_company["legal_name"],
                document_types=tuple(resolved.transfer["requested_documents"]),
                validity_days=settings.CONSENT_VALIDITY_DAYS,
                file_retention_days=settings.UPLOAD_FILE_RETENTION_DAYS,
            ),
            version=CURRENT_NOTICE_VERSION,
        )

        now = datetime.now(timezone.utc)
        result = (
            self._db.table("consents")
            .insert(
                {
                    "transfer_id": resolved.transfer["id"],
                    "employee_ref_id": resolved.employee["id"],
                    "kind": "withdrawal",
                    "supersedes_id": grant["id"],
                    "scope_documents": scope,
                    "granted_to_company_id": resolved.transfer["to_company_id"],
                    "consent_text_version": CURRENT_NOTICE_VERSION,
                    "consent_text": notice,
                    "consent_language": DEFAULT_LANGUAGE,
                    "verification_method": "email_otp",
                    "verified_at": now.isoformat(),
                    "ip_address": ip_address,
                    "user_agent": user_agent[:512] if user_agent else None,
                    "granted_at": now.isoformat(),
                }
            )
            .execute()
        )
        return result.data[0]

    def _handle_post_withdrawal(self, resolved: ResolvedToken) -> None:
        """Stop a transfer that has not already completed, and release any bytes.

        Withdrawal halts future processing; it cannot recall documents already
        delivered, and the notice says so plainly.

        What it CAN do, and what notice v2.0.0 promises it does, is delete
        documents the platform is still holding: "Withdrawing stops any transfer
        that has not already completed, and deletes any documents we are holding
        for it." Anything already collected is beyond reach and is left alone -
        the row still records that it moved, which is the honest position rather
        than a deletion that implies a recall.

        The purge runs before the status change. If it ran after, a failure
        between the two would leave a cancelled transfer still holding files,
        which is the combination the promise exists to rule out.
        """
        status = resolved.transfer["status"]
        transfer_id = UUID(resolved.transfer["id"])

        purged = purge_transfer_documents(
            self._db,
            self._audit,
            transfer_id=transfer_id,
            reason=REASON_WITHDRAWN,
            company_id=resolved.transfer["to_company_id"],
            actor_type="employee",
            actor_id=resolved.employee["id"],
        )
        if purged:
            logger.info(
                "Withdrawal released %s held document(s) for transfer %s",
                purged,
                transfer_id,
            )

        if status in ("requested", "consent_pending", "consented"):
            self._update_transfer_status(transfer_id, "cancelled")
        elif status == "in_progress":
            # The state machine has no in_progress -> cancelled edge, so an
            # in-flight transfer is failed with an explicit reason instead.
            self._update_transfer_status(
                transfer_id,
                "failed",
                extra={
                    "failure_code": "consent_withdrawn",
                    "failure_detail": "The employee withdrew consent during transfer.",
                },
            )

    def _handle_decline(
        self,
        resolved: ResolvedToken,
        ip_address: str | None,
        user_agent: str | None,
        request_id: str | None,
    ) -> DecisionResult:
        """Record a refusal. No consent row is written - there is no consent.

        What a refusal means depends on what was being asked. Refusing a GRANT
        cancels the transfer. Refusing a WITHDRAWAL means the employee changed
        their mind about withdrawing, so the existing consent and the transfer
        must both be left exactly as they were.
        """
        purpose = resolved.token["purpose"]
        self._consume_token(resolved.token["id"])

        if purpose == "grant":
            self._update_transfer_status(UUID(resolved.transfer["id"]), "cancelled")

        self._audit.record(
            actor_type="employee",
            actor_id=resolved.employee["id"],
            action=(
                "consent.declined"
                if purpose == "grant"
                else "consent.withdrawal_abandoned"
            ),
            entity_type="transfer",
            entity_id=resolved.transfer["id"],
            company_id=resolved.transfer["to_company_id"],
            transfer_id=resolved.transfer["id"],
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        logger.info(
            "Consent %s for transfer %s",
            "declined" if purpose == "grant" else "withdrawal abandoned",
            resolved.transfer["id"],
        )
        return DecisionResult(
            transfer_id=UUID(resolved.transfer["id"]), declined=True
        )

    # --- small helpers -------------------------------------------------------

    def _consume_token(self, token_id: str) -> None:
        """Spend a token atomically.

        The `.is_("consumed_at", "null")` filter makes this a compare-and-set:
        two concurrent requests cannot both consume the same token, because the
        second one matches no rows.
        """
        result = (
            self._db.table("consent_tokens")
            .update({"consumed_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", token_id)
            .is_("consumed_at", "null")
            .execute()
        )
        if not result.data:
            raise ConsentTokenConsumedError

    def _invalidate_token(self, token_id: str, reason: str) -> None:
        (
            self._db.table("consent_tokens")
            .update(
                {
                    "invalidated_at": datetime.now(timezone.utc).isoformat(),
                    "invalidation_reason": reason,
                }
            )
            .eq("id", token_id)
            .is_("consumed_at", "null")
            .execute()
        )

    def platform_custody_permitted(self, transfer_id: UUID) -> bool:
        """May the platform hold this transfer's document bytes?

        Answered from the notice the employee actually read, not from what the
        platform is capable of. A consent granted under v1.0.0 was given against
        text saying "We do not store the contents of your documents", so that
        transfer can only ever be fulfilled by the releasing company sending
        files directly - the browser upload path is closed to it permanently.

        Fails closed in every direction: no grant, a withdrawn or lapsed grant,
        or an unrecognised notice version all mean no. Consent that is not
        currently active is not consent to custody either.
        """
        grant = self._get_active_grant(transfer_id)
        if grant is None:
            return False
        return permits_platform_custody(grant.get("consent_text_version"))

    def _enforce_request_budget(self, transfer_id: UUID) -> None:
        """Cap how many consent requests one transfer may generate.

        WHY THIS IS COUNTED IN THE DATABASE, NOT IN MEMORY
        --------------------------------------------------
        The employee is a third party. They did not ask to be emailed, they
        cannot opt out, and they have no account here - so the ceiling on mail
        sent to them has to hold across process restarts and across every
        instance serving traffic. The in-process limiter does neither; it is
        the right tool for a caller-facing budget and the wrong one for this.

        WHY THE TOKEN ROWS ARE THE RIGHT EVIDENCE
        -----------------------------------------
        Asking again invalidates the previous token and mints a new one, and
        OTP_MAX_SENDS is counted per token - so re-requesting resets the only
        cap that existed, and an authenticated company could loop the endpoint
        indefinitely. Superseded tokens are marked invalidated rather than
        deleted, so every past mint leaves a row behind. Counting those rows
        means the attack writes its own evidence, and no amount of re-minting
        can lower the count.
        """
        window_start = datetime.now(timezone.utc) - timedelta(
            minutes=settings.CONSENT_REQUEST_WINDOW_MINUTES
        )

        recent = (
            self._db.table("consent_tokens")
            .select("created_at")
            .eq("transfer_id", str(transfer_id))
            .eq("purpose", "grant")
            .gte("created_at", window_start.isoformat())
            .execute()
        ).data

        if len(recent) < settings.CONSENT_REQUEST_MAX_PER_TRANSFER:
            return

        # Retry when the oldest request in the window falls out of it.
        oldest = min(
            (self._parse_moment(row.get("created_at")) for row in recent),
            default=None,
        )
        if oldest is None:
            retry_after = settings.CONSENT_REQUEST_WINDOW_MINUTES * 60
        else:
            resets_at = oldest + timedelta(
                minutes=settings.CONSENT_REQUEST_WINDOW_MINUTES
            )
            retry_after = max(
                1, int((resets_at - datetime.now(timezone.utc)).total_seconds())
            )

        logger.warning(
            "Consent request budget exhausted for transfer %s (%s in window)",
            transfer_id,
            len(recent),
        )
        raise RateLimitExceeded(retry_after)

    @staticmethod
    def _parse_moment(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            moment = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)

    def _invalidate_live_tokens(
        self, *, transfer_id: UUID, purpose: str, reason: str
    ) -> None:
        rows = (
            self._db.table("consent_tokens")
            .select("id")
            .eq("transfer_id", str(transfer_id))
            .eq("purpose", purpose)
            .is_("consumed_at", "null")
            .is_("invalidated_at", "null")
            .execute()
        ).data
        for row in rows:
            self._invalidate_token(row["id"], reason)

    def _update_transfer_status(
        self, transfer_id: UUID, status: str, extra: dict | None = None
    ) -> None:
        payload = {"status": status}
        if extra:
            payload.update(extra)
        (
            self._db.table("transfers")
            .update(payload)
            .eq("id", str(transfer_id))
            .execute()
        )

    def _get_active_grant(self, transfer_id: UUID) -> dict | None:
        """The grant for a transfer, if it exists, is unwithdrawn and unexpired."""
        rows = (
            self._db.table("consents")
            .select("id,scope_documents,expires_at,kind")
            .eq("transfer_id", str(transfer_id))
            .eq("kind", "grant")
            .limit(1)
            .execute()
        ).data
        if not rows:
            return None

        grant = rows[0]
        if self._is_past(grant.get("expires_at"), default_when_unparseable=True):
            return None

        withdrawals = (
            self._db.table("consents")
            .select("id")
            .eq("supersedes_id", grant["id"])
            .limit(1)
            .execute()
        ).data
        if withdrawals:
            return None

        return grant

    def _has_active_consent(self, transfer_id: UUID) -> bool:
        return self._get_active_grant(transfer_id) is not None

    def _get_transfer(self, transfer_id: UUID) -> dict:
        rows = (
            self._db.table("transfers")
            .select("*")
            .eq("id", str(transfer_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Transfer not found.")
        return rows[0]

    def get_employee_for_token(self, employee_ref_id: str) -> dict:
        """Public accessor used by the router to mask a delivery destination."""
        return self._get_employee(employee_ref_id)

    def _get_employee(self, employee_ref_id: str) -> dict:
        rows = (
            self._db.table("employees_ref")
            .select("id,full_name,email,email_hash,phone")
            .eq("id", str(employee_ref_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Employee record not found.")
        return rows[0]

    def _get_company(self, company_id: str) -> dict:
        rows = (
            self._db.table("companies")
            .select("id,legal_name,status")
            .eq("id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Company not found.")
        return rows[0]

    @staticmethod
    def _is_past(value: str | None, *, default_when_unparseable: bool) -> bool:
        """True if a timestamp is in the past.

        A None value means "no deadline" and is not past. An unparseable value
        returns default_when_unparseable, which every caller sets to True:
        a deadline we cannot read is treated as already passed.
        """
        if value is None:
            return False
        try:
            moment = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            logger.warning("Unparseable timestamp on a consent token")
            return default_when_unparseable
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment <= datetime.now(timezone.utc)

    @staticmethod
    def masked_destination(employee: dict) -> str:
        if employee.get("email"):
            return mask_email(employee["email"])
        if employee.get("phone"):
            return mask_phone(employee["phone"])
        return "***"
