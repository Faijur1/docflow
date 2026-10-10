"""Proving control of a company's own email domain.

WHAT ACCEPTING A CODE ESTABLISHES, EXACTLY
------------------------------------------
That somebody can receive mail at an address on the claimed domain. That is
worth having - it stops a registrant asserting a domain they have nothing to do
with, which is what the old self-declared `verified_domain` allowed - and it is
all it establishes.

It does not show the company exists, still trades, or that this person may act
for it. So accepting a code sets `verified_domain` and leaves `status` at
`pending_verification`: the domain is proven by machine, the company is
approved by a person, and the two are different questions.

WHY NOT A LINK
--------------
The registrant already has an account and can sign in - they are allowed to,
precisely so they can be told they are waiting. A code they type while signed
in needs no token in a URL, no public route, and cannot be forwarded to
somebody who would then be acting as them.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.core.config import settings
from app.core.email_domains import domain_of, is_free_provider
from app.core.exceptions import DocFlowError, NotFoundError
from app.core.otp import generate_otp, hash_otp, verify_otp
from app.services.audit_service import AuditService
from app.services.notifications import NotificationSender

logger = logging.getLogger(__name__)


class DomainVerificationNotApplicableError(DocFlowError):
    """This company is not being verified by domain.

    Raised for a company on the documents path, and for one whose domain is
    already proven. Both are "there is nothing to do here" rather than a
    failure, and neither should be reported as a code problem.
    """

    status_code = 409
    message = "This company is not being verified by email domain."


class NoLiveCodeError(DocFlowError):
    status_code = 409
    message = "No verification code is outstanding. Ask for a new one."


class CodeInvalidError(DocFlowError):
    status_code = 400
    message = "That code is not correct."


class CodeExpiredError(DocFlowError):
    status_code = 400
    message = "That code has expired. Ask for a new one."


class CodeAttemptsExhaustedError(DocFlowError):
    status_code = 429
    message = "Too many incorrect codes. Ask for a new one."


class DomainVerificationService:
    def __init__(
        self, db, audit: AuditService, notifier: NotificationSender
    ) -> None:
        self._db = db
        self._audit = audit
        self._notifier = notifier

    # =========================================================================
    # Issuing
    # =========================================================================

    def issue(
        self,
        *,
        company_id: UUID,
        actor_type: str,
        actor_id: UUID | None,
        company_user_id: UUID | None,
        sent_to: str,
        request_id: str | None = None,
    ) -> dict:
        """Send a code to an address on the company's claimed domain.

        Refuses when there is nothing to prove: a company on the documents
        path has no domain to check, and one already verified does not need
        checking again.
        """
        company = self._get_company(company_id)

        if company.get("verification_path") != "domain":
            raise DomainVerificationNotApplicableError()
        if company.get("domain_verified_at"):
            raise DomainVerificationNotApplicableError(
                "This company's domain is already verified."
            )

        domain = company.get("claimed_domain")
        if not domain or is_free_provider(domain):
            # Should not happen - the path is derived from the same address -
            # but a company whose claim is a mailbox provider cannot be
            # verified this way and must not be told it can.
            logger.warning(
                "Company %s is on the domain path with claim %r", company_id, domain
            )
            raise DomainVerificationNotApplicableError()

        address = sent_to.strip().lower()
        if domain_of(address) != domain:
            # The code must go to the domain being proven. Sending it anywhere
            # else would prove control of a different mailbox.
            raise DomainVerificationNotApplicableError(
                "The code can only be sent to an address on the company's own "
                "domain."
            )

        # A second request supersedes the first. Two live codes mean the one
        # the registrant is reading may not be the one that works.
        self._invalidate_live(company_id, "superseded_by_new_request")

        otp = generate_otp()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.OTP_EXPIRE_MINUTES
        )

        row = (
            self._db.table("company_domain_verifications")
            .insert(
                {
                    "company_id": str(company_id),
                    "company_user_id": str(company_user_id) if company_user_id else None,
                    # Captured now, so a later change to the company's claim
                    # cannot retroactively alter what an accepted code
                    # attested to.
                    "domain": domain,
                    "sent_to": address,
                    "otp_hash": hash_otp(otp, "pending"),
                    "expires_at": expires_at.isoformat(),
                }
            )
            .execute()
        ).data[0]

        # hash_otp binds the code to a row id, and the id only exists after the
        # insert. Rehashed against the real id so a code issued for one
        # verification cannot be replayed against another.
        self._db.table("company_domain_verifications").update(
            {"otp_hash": hash_otp(otp, row["id"])}
        ).eq("id", row["id"]).execute()

        try:
            self._notifier.send_otp(
                email=address,
                otp=otp,
                expires_in_minutes=settings.OTP_EXPIRE_MINUTES,
            )
        except Exception:
            # A code nobody received proves nothing and would sit there
            # blocking the next request through the one-live index.
            self._invalidate_live(company_id, "delivery_failed")
            logger.exception(
                "Could not deliver a domain verification code for company %s",
                company_id,
            )
            raise

        self._audit.record(
            # Taken from the caller, not inferred. This route accepts an
            # API key as well as a session, and audit_log requires any
            # non-system actor to be identified - so actor_type and actor_id
            # have to travel together or the write is rejected. AuditService
            # never raises, so getting this wrong loses the record silently.
            actor_type=actor_type,
            actor_id=actor_id,
            action="company.domain_verification_sent",
            entity_type="company",
            entity_id=str(company_id),
            company_id=company_id,
            request_id=request_id,
            # The domain, not the address: the domain is the company's public
            # identity and the address is a person's mailbox.
            metadata={"domain": domain},
        )

        logger.info("Domain verification code issued for company %s", company_id)
        return {"domain": domain, "expires_in_minutes": settings.OTP_EXPIRE_MINUTES}

    # =========================================================================
    # Confirming
    # =========================================================================

    def confirm(
        self,
        *,
        company_id: UUID,
        otp: str,
        actor_type: str = "system",
        actor_id: UUID | None = None,
        company_user_id: UUID | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Accept a code, and record what it proved.

        Sets verified_domain and domain_verified_at, and marks the registrant's
        own address verified - the code arrived there, which is the only
        honest basis for that column.

        Leaves status alone. The company is still waiting on a person.
        """
        live = self._get_live(company_id)

        if self._is_past(live.get("expires_at")):
            self._invalidate_live(company_id, "expired")
            raise CodeExpiredError()

        attempts = int(live.get("attempts") or 0)
        if attempts >= settings.OTP_MAX_ATTEMPTS:
            self._invalidate_live(company_id, "attempts_exhausted")
            raise CodeAttemptsExhaustedError()

        if not verify_otp(otp, live["id"], live["otp_hash"]):
            attempts += 1
            self._db.table("company_domain_verifications").update(
                {"attempts": attempts}
            ).eq("id", live["id"]).execute()

            self._audit.record(
                actor_type=actor_type,
                actor_id=actor_id,
                action="company.domain_verification_failed",
                entity_type="company",
                entity_id=str(company_id),
                company_id=company_id,
                outcome="failure",
                request_id=request_id,
                metadata={"attempt": attempts},
            )

            if attempts >= settings.OTP_MAX_ATTEMPTS:
                self._invalidate_live(company_id, "attempts_exhausted")
                logger.warning(
                    "Domain verification for company %s disabled after %s "
                    "failed codes",
                    company_id,
                    attempts,
                )
                raise CodeAttemptsExhaustedError()

            raise CodeInvalidError()

        now = datetime.now(timezone.utc).isoformat()

        self._db.table("company_domain_verifications").update(
            {"verified_at": now}
        ).eq("id", live["id"]).execute()

        # The domain recorded on the CODE, not the company's current claim. If
        # the claim changed after the code was sent, what was proven is what
        # was sent to.
        self._db.table("companies").update(
            {"verified_domain": live["domain"], "domain_verified_at": now}
        ).eq("id", str(company_id)).execute()

        if live.get("company_user_id"):
            # The code arrived at this person's address, which is the only
            # honest basis for marking it verified.
            self._db.table("company_users").update(
                {"email_verified_at": now}
            ).eq("id", live["company_user_id"]).execute()

        self._audit.record(
            # Taken from the caller, not inferred. This route accepts an
            # API key as well as a session, and audit_log requires any
            # non-system actor to be identified - so actor_type and actor_id
            # have to travel together or the write is rejected. AuditService
            # never raises, so getting this wrong loses the record silently.
            actor_type=actor_type,
            actor_id=actor_id,
            action="company.domain_verified",
            entity_type="company",
            entity_id=str(company_id),
            company_id=company_id,
            request_id=request_id,
            metadata={"domain": live["domain"]},
        )

        logger.info(
            "Company %s proved control of %s; still awaiting approval",
            company_id,
            live["domain"],
        )
        return {
            "domain": live["domain"],
            "domain_verified": True,
            # Said explicitly, because proving a domain is the smaller half and
            # a caller that assumed otherwise would tell the user they are done.
            "company_status": self._get_company(company_id)["status"],
        }

    # =========================================================================
    # Internals
    # =========================================================================

    def _get_company(self, company_id: UUID) -> dict:
        rows = (
            self._db.table("companies")
            .select(
                "id,legal_name,status,verification_path,claimed_domain,"
                "verified_domain,domain_verified_at"
            )
            .eq("id", str(company_id))
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NotFoundError("Company not found.")
        return rows[0]

    def _get_live(self, company_id: UUID) -> dict:
        rows = (
            self._db.table("company_domain_verifications")
            .select("*")
            .eq("company_id", str(company_id))
            .is_("verified_at", "null")
            .is_("invalidated_at", "null")
            .limit(1)
            .execute()
        ).data
        if not rows:
            raise NoLiveCodeError()
        return rows[0]

    def _invalidate_live(self, company_id: UUID, reason: str) -> None:
        live = (
            self._db.table("company_domain_verifications")
            .select("id")
            .eq("company_id", str(company_id))
            .is_("verified_at", "null")
            .is_("invalidated_at", "null")
            .execute()
        ).data
        for row in live:
            self._db.table("company_domain_verifications").update(
                {
                    "invalidated_at": datetime.now(timezone.utc).isoformat(),
                    "invalidation_reason": reason[:100],
                }
            ).eq("id", row["id"]).execute()

    @staticmethod
    def _is_past(value: str | None) -> bool:
        """An unreadable timestamp counts as expired.

        A value we cannot interpret must not be treated as permission.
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
