"""Outbound notification delivery for consent flows.

Two implementations behind one interface, selected by EMAIL_PROVIDER:

    logging  LoggingNotificationSender - writes to the log, sends nothing.
             Development only; refuses to construct in production.
    resend   ResendNotificationSender - real delivery via the Resend API.

LOGGING RULE FOR THIS MODULE
----------------------------
Never log the API key, an OTP, a consent token or URL, a message body, or a
full email address. Recipients are masked; the only identifiers logged are
Resend's own message id and HTTP status codes, neither of which discloses
anything about the employee.

A NOTE ON THE SECURITY MODEL
---------------------------
The consent link and the OTP are separate factors but travel the same channel -
the employee's mailbox. Anyone with persistent access to that mailbox holds
both. That is a real limitation of email-only verification, mitigated here by
sending them as separate messages and by the OTP's short life and attempt cap.
Moving the OTP to SMS (the schema already models 'sms_otp') would make the two
factors genuinely independent, and is the right upgrade before handling
documents at scale.
"""

from __future__ import annotations

import logging
import time
from typing import Protocol

import httpx

from app.core.config import settings
from app.core.otp import mask_email
from app.services.email_templates import (
    invite_email,
    withdrawal_request_email,
    consent_request_email,
    otp_email,
    password_reset_email,
)

logger = logging.getLogger(__name__)

_RESEND_ENDPOINT = "https://api.resend.com/emails"

# Conditions worth retrying: the request was well-formed and the failure was
# transient. A 4xx means the request itself is wrong - retrying it only burns
# the rate budget and delays the error the caller needs to see.
_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class NotificationError(Exception):
    """Raised when a message could not be delivered.

    Carries no message content, so it is safe to log and safe to let bubble
    into an error handler.
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        self.permanent = permanent
        super().__init__(message)


class NotificationSender(Protocol):
    """Delivers consent links and OTPs to an employee."""

    def send_consent_request(
        self,
        *,
        email: str,
        employee_name: str,
        consent_url: str,
        from_company: str,
        to_company: str,
    ) -> None: ...

    def send_withdrawal_request(
        self,
        *,
        email: str,
        employee_name: str,
        consent_url: str,
        from_company: str,
        to_company: str,
    ) -> None: ...

    def send_otp(self, *, email: str, otp: str, expires_in_minutes: int) -> None: ...

    def send_password_reset(
        self,
        *,
        email: str,
        full_name: str,
        reset_url: str,
        expires_in_minutes: int,
    ) -> None: ...

    def send_invite(
        self,
        *,
        email: str,
        full_name: str,
        company_name: str,
        inviter_name: str | None,
        invite_url: str,
        expires_in_hours: int,
    ) -> None: ...


# -----------------------------------------------------------------------------
# Development sender
# -----------------------------------------------------------------------------


class LoggingNotificationSender:
    """Development-only sender. Logs what would have been delivered.

    This writes the OTP and the consent link to the application log, which is a
    deliberate development affordance and a serious problem anywhere else - so
    it refuses to be constructed in production. Settings validation rejects the
    combination first; this is the second barrier.
    """

    def __init__(self) -> None:
        if settings.is_production:
            raise RuntimeError(
                "LoggingNotificationSender writes OTPs to the log and must not "
                "be used in production. Set EMAIL_PROVIDER=resend."
            )

    def send_consent_request(
        self,
        *,
        email: str,
        employee_name: str,
        consent_url: str,
        from_company: str,
        to_company: str,
    ) -> None:
        logger.warning(
            "[DEV ONLY] Consent request (%s -> %s) would be emailed to %s: %s",
            from_company,
            to_company,
            email,
            consent_url,
        )

    def send_withdrawal_request(
        self,
        *,
        email: str,
        employee_name: str,
        consent_url: str,
        from_company: str,
        to_company: str,
    ) -> None:
        logger.warning(
            "[DEV ONLY] Withdrawal request (%s -> %s) would be emailed to %s: %s",
            from_company,
            to_company,
            email,
            consent_url,
        )

    def send_otp(self, *, email: str, otp: str, expires_in_minutes: int) -> None:
        logger.warning(
            "[DEV ONLY] OTP for %s is %s (valid %s minutes)",
            email,
            otp,
            expires_in_minutes,
        )

    def send_password_reset(
        self, *, email: str, full_name: str, reset_url: str, expires_in_minutes: int
    ) -> None:
        logger.warning(
            "[DEV ONLY] Password reset for %s (valid %s minutes): %s",
            email,
            expires_in_minutes,
            reset_url,
        )

    def send_invite(
        self,
        *,
        email: str,
        full_name: str,
        company_name: str,
        inviter_name: str | None,
        invite_url: str,
        expires_in_hours: int,
    ) -> None:
        logger.warning(
            "[DEV ONLY] Invite for %s to %s (valid %s hours): %s",
            email,
            company_name,
            expires_in_hours,
            invite_url,
        )


# -----------------------------------------------------------------------------
# Resend
# -----------------------------------------------------------------------------


class ResendNotificationSender:
    """Delivers email through the Resend API.

    Implemented directly against the HTTP endpoint rather than through the
    `resend` SDK, which keeps the API key in module-global mutable state
    (`resend.api_key = ...`). Explicit construction here means the key stays in
    one object, is never assigned to a global, and timeout and retry behaviour
    are ours to set.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        key = api_key or settings.RESEND_API_KEY
        if not key:
            # Should be unreachable: settings validation rejects this at boot.
            raise RuntimeError("RESEND_API_KEY is not configured.")
        self._api_key = key
        self._from = f"{settings.EMAIL_FROM_NAME} <{settings.EMAIL_FROM}>"
        self._client = client

    # --- public interface --------------------------------------------------

    def send_consent_request(
        self,
        *,
        email: str,
        employee_name: str,
        consent_url: str,
        from_company: str,
        to_company: str,
    ) -> None:
        content = consent_request_email(
            employee_name=employee_name,
            from_company=from_company,
            to_company=to_company,
            consent_url=consent_url,
        )
        self._send(email, content, purpose="consent_request")

    def send_withdrawal_request(
        self,
        *,
        email: str,
        employee_name: str,
        consent_url: str,
        from_company: str,
        to_company: str,
    ) -> None:
        content = withdrawal_request_email(
            employee_name=employee_name,
            from_company=from_company,
            to_company=to_company,
            consent_url=consent_url,
        )
        self._send(email, content, purpose="withdrawal_request")

    def send_otp(self, *, email: str, otp: str, expires_in_minutes: int) -> None:
        content = otp_email(otp=otp, expires_in_minutes=expires_in_minutes)
        self._send(email, content, purpose="otp")

    def send_password_reset(
        self, *, email: str, full_name: str, reset_url: str, expires_in_minutes: int
    ) -> None:
        content = password_reset_email(
            full_name=full_name,
            reset_url=reset_url,
            expires_in_minutes=expires_in_minutes,
        )
        self._send(email, content, purpose="password_reset")

    def send_invite(
        self,
        *,
        email: str,
        full_name: str,
        company_name: str,
        inviter_name: str | None,
        invite_url: str,
        expires_in_hours: int,
    ) -> None:
        content = invite_email(
            full_name=full_name,
            company_name=company_name,
            inviter_name=inviter_name,
            invite_url=invite_url,
            expires_in_hours=expires_in_hours,
        )
        self._send(email, content, purpose="invite")

    # --- transport ---------------------------------------------------------

    def _send(self, to: str, content, *, purpose: str) -> None:
        # ENFORCED HERE, at the single point every message passes through.
        #
        # When the deployment has declared one permitted recipient, delivery
        # to anybody else is refused before the request is made. The provider
        # would refuse it anyway when the shared sender is in use - this gets
        # there first, says so in our own words, and does not depend on the
        # provider's behaviour staying the same.
        allowed = settings.UNSAFE_STAGING_EMAIL_RECIPIENT.strip().lower()
        if allowed and to.strip().lower() != allowed:
            logger.error(
                "Refusing to deliver %s to %s: this deployment restricts mail "
                "to one address (UNSAFE_STAGING_EMAIL_RECIPIENT)",
                purpose,
                mask_email(to),
            )
            raise NotificationError(
                "This deployment can only send email to its configured "
                "address.",
                permanent=True,
            )

        payload = {
            "from": self._from,
            "to": [to],
            "subject": content.subject,
            "text": content.text,
            "html": content.html,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        masked = mask_email(to)
        attempts = settings.EMAIL_MAX_RETRIES + 1
        last_error: str = "unknown"

        for attempt in range(1, attempts + 1):
            try:
                response = self._post(payload, headers)
            except httpx.HTTPError as exc:
                # Network-level failure: transient by nature, so retry.
                last_error = type(exc).__name__
                if attempt < attempts:
                    self._backoff(attempt)
                    continue
                break

            if response.status_code < 300:
                # Resend returns {"id": "..."} - an opaque handle, safe to log
                # and useful for tracing a delivery in their dashboard.
                message_id = self._message_id(response)
                logger.info(
                    "Delivered %s to %s (message_id=%s, attempt=%s)",
                    purpose,
                    masked,
                    message_id,
                    attempt,
                )
                return

            status = response.status_code
            if status not in _RETRYABLE_STATUS:
                # Permanent: a bad recipient, a rejected sender, a bad key.
                # The response body can echo the payload, so it is never logged.
                logger.error(
                    "Permanent failure delivering %s to %s (status=%s)",
                    purpose,
                    masked,
                    status,
                )
                raise NotificationError(
                    "The message could not be delivered.", permanent=True
                )

            last_error = f"status={status}"
            logger.warning(
                "Transient failure delivering %s to %s (status=%s, attempt=%s/%s)",
                purpose,
                masked,
                status,
                attempt,
                attempts,
            )
            if attempt < attempts:
                self._backoff(attempt)

        logger.error(
            "Giving up delivering %s to %s after %s attempts (%s)",
            purpose,
            masked,
            attempts,
            last_error,
        )
        raise NotificationError("The message could not be delivered.")

    def _post(self, payload: dict, headers: dict) -> httpx.Response:
        if self._client is not None:
            return self._client.post(_RESEND_ENDPOINT, json=payload, headers=headers)
        with httpx.Client(
            timeout=settings.EMAIL_TIMEOUT_SECONDS, follow_redirects=False
        ) as client:
            return client.post(_RESEND_ENDPOINT, json=payload, headers=headers)

    @staticmethod
    def _message_id(response: httpx.Response) -> str:
        try:
            value = response.json().get("id")
        except Exception:
            return "unknown"
        return value if isinstance(value, str) else "unknown"

    @staticmethod
    def _backoff(attempt: int) -> None:
        """Short, bounded backoff.

        Kept small on purpose: this runs inside a request the employee is
        waiting on, so the total added latency stays under a second rather than
        following a conventional multi-second schedule.
        """
        time.sleep(0.25 * (2 ** (attempt - 1)))


# -----------------------------------------------------------------------------
# Selection
# -----------------------------------------------------------------------------


def get_notification_sender() -> NotificationSender:
    """FastAPI dependency selecting the sender for this environment.

    Settings validation has already rejected the unsafe combinations (logging in
    production, resend without a key), so this only has to dispatch.
    """
    if settings.EMAIL_PROVIDER == "resend":
        return ResendNotificationSender()
    return LoggingNotificationSender()
