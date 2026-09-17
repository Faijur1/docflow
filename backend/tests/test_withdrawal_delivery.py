"""Delivering the withdrawal link.

WHY THIS FILE EXISTS
--------------------
create_withdrawal_request minted a token, wrote an audit entry, returned the
plaintext - and never sent anything. The router discards the plaintext, and the
response carries no token by design, so the token was created and immediately
unreachable by anyone. The endpoint answered 201, the portal said "check your
email", and no email existed.

Nothing caught it because no test asserted that a withdrawal request sends
anything, and a stub notifier is perfectly happy to record nothing. So the tests
here assert delivery happened, and that what was delivered is about stopping a
transfer rather than approving one.

That distinction is not cosmetic. Someone trying to halt a transfer who receives
"approve this request" reads it as a system that did not hear them, or as a
second request to refuse.

DPDP s.6(6) requires withdrawal to be as easy as granting, and the consent
notice promises it in those words - in both published versions, sealed into every
consent record. An unsendable link is a broken promise, not a missing feature.
"""

from __future__ import annotations

import uuid

import pytest

from app.services.email_templates import (
    consent_request_email,
    withdrawal_request_email,
)
from tests.test_consent import (  # noqa: F401
    EMPLOYEE_EMAIL,
    TRANSFER,
    CapturingNotifier,
    StubClient,
    db,
    notifier,
    service,
)


# -----------------------------------------------------------------------------
# It is actually sent
# -----------------------------------------------------------------------------


def test_requesting_withdrawal_sends_the_link(service, db, notifier) -> None:
    """The bug, as a test.

    Without this the token exists and nobody can reach it: the response carries
    no token, and the router throws the plaintext away.
    """
    from app.services.consent_service import ConsentService  # noqa: F401

    _grant_consent(service, db, notifier)

    token_row, plaintext = service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )

    assert notifier.withdrawal_urls, "the withdrawal link was never sent"
    assert len(notifier.withdrawal_urls) == 1
    assert plaintext in notifier.withdrawal_urls[0], (
        "the link sent does not carry the token that was minted"
    )


def test_the_link_points_at_the_consent_portal(service, db, notifier) -> None:
    from app.core.config import settings

    _grant_consent(service, db, notifier)
    service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )
    assert notifier.withdrawal_urls[0].startswith(settings.CONSENT_PORTAL_URL)


def test_the_withdrawal_link_is_not_the_grant_link(service, db, notifier) -> None:
    """Two different tokens for two different decisions."""
    _grant_consent(service, db, notifier)
    service.create_withdrawal_request(
        transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
    )
    assert notifier.withdrawal_urls[0] not in notifier.consent_urls


def test_a_delivery_failure_does_not_silently_succeed(service, db, notifier) -> None:
    """A withdrawal that cannot be delivered must not report success.

    Reporting 201 with nothing sent is exactly how this went unnoticed.
    """

    def failing(**_kwargs):
        raise RuntimeError("mailer unreachable")

    _grant_consent(service, db, notifier)
    notifier.send_withdrawal_request = failing

    with pytest.raises(RuntimeError):
        service.create_withdrawal_request(
            transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
        )


def test_a_mismatched_email_sends_nothing(service, db, notifier) -> None:
    """The address check must come before any delivery.

    Otherwise the endpoint becomes a way to mail an arbitrary address on demand.
    """
    from app.core.exceptions import NotFoundError

    _grant_consent(service, db, notifier)
    with pytest.raises(NotFoundError):
        service.create_withdrawal_request(
            transfer_id=uuid.UUID(TRANSFER), email="someone.else@mail.example"
        )
    assert notifier.withdrawal_urls == []


def test_no_active_consent_sends_nothing(service, db, notifier) -> None:
    from app.core.exceptions import ConsentRequiredError

    with pytest.raises(ConsentRequiredError):
        service.create_withdrawal_request(
            transfer_id=uuid.UUID(TRANSFER), email=EMPLOYEE_EMAIL
        )
    assert notifier.withdrawal_urls == []


# -----------------------------------------------------------------------------
# What it says
# -----------------------------------------------------------------------------

CTX = dict(
    employee_name="Asha Menon",
    from_company="Old Employer Pvt Ltd",
    to_company="New Employer Pvt Ltd",
    consent_url="https://portal.example/consent/tok",
)


def test_the_email_is_about_withdrawing_not_approving() -> None:
    content = withdrawal_request_email(**CTX)
    assert "withdraw" in content.subject.lower()
    for part in (content.text.lower(), content.html.lower()):
        assert "withdraw" in part
        # The words that would make someone think they had been ignored.
        assert "has asked to receive" not in part
        assert "review this request" not in part


def test_it_is_a_different_message_from_the_grant_request() -> None:
    withdrawal = withdrawal_request_email(**CTX)
    grant = consent_request_email(**CTX)
    assert withdrawal.subject != grant.subject
    assert withdrawal.text != grant.text


def test_it_states_what_withdrawal_cannot_do() -> None:
    """The consent notice says a recall is impossible; the email must agree.

    Promising a recall here would be a promise nothing can keep.
    """
    content = withdrawal_request_email(**CTX)
    assert "cannot recall" in content.text.lower()


def test_it_states_that_held_documents_are_deleted() -> None:
    """Notice v2.0.0's promise, repeated where the person is acting on it."""
    content = withdrawal_request_email(**CTX)
    assert "delete" in content.text.lower()


def test_it_says_no_reason_is_needed() -> None:
    """DPDP s.6(6): as easy to withdraw as to give."""
    content = withdrawal_request_email(**CTX)
    assert "do not need to give a reason" in content.text.lower()


def test_it_carries_no_one_time_password() -> None:
    """The OTP travels separately, as it does for the grant flow."""
    content = withdrawal_request_email(**CTX)
    for part in (content.text.lower(), content.html.lower()):
        assert "one-time password" in part, "the next step should be explained"
        # But no actual code in this message.
        assert not any(
            token.isdigit() and len(token) == 6 for token in part.split()
        )


def test_company_names_are_escaped_in_the_html() -> None:
    """A legal name is attacker-influenced text by the time it reaches an inbox."""
    content = withdrawal_request_email(
        **{**CTX, "to_company": '<script>alert(1)</script>'}
    )
    assert "<script>" not in content.html
    assert "&lt;script&gt;" in content.html


# -----------------------------------------------------------------------------


def _grant_consent(service, db, notifier) -> None:
    """Put an active grant on the fixture transfer so withdrawal is possible."""
    from tests.test_consent import _grant

    _grant(service, notifier)


# -----------------------------------------------------------------------------
# The senders actually implement the protocol
# -----------------------------------------------------------------------------
# NotificationSender is a typing.Protocol, so it is structural: a concrete
# sender missing a method is not caught at import, not caught by mypy unless
# something explicitly annotates against the protocol, and not caught by any
# test that uses a stub notifier.
#
# That gap is not hypothetical. The withdrawal method was added to the protocol
# and to the development sender, and MISSED on the Resend sender - the only one
# that actually sends mail. Every test passed, because every test used the stub.
# The next real withdrawal would have raised AttributeError and returned 500.


def test_every_sender_implements_the_whole_protocol() -> None:
    """Checked by reflection, so adding a method to the protocol cannot be
    half-done again."""
    from app.services.notifications import (
        LoggingNotificationSender,
        NotificationSender,
        ResendNotificationSender,
    )

    required = [
        name
        for name in dir(NotificationSender)
        if name.startswith("send_")
    ]
    assert required, "the protocol declares no send methods; this test is vacuous"

    for sender in (LoggingNotificationSender, ResendNotificationSender):
        missing = [name for name in required if not hasattr(sender, name)]
        assert not missing, f"{sender.__name__} is missing {missing}"


def test_the_stub_notifier_matches_the_protocol_too() -> None:
    """Otherwise the tests pass against a shape production does not have."""
    from app.services.notifications import NotificationSender

    required = [n for n in dir(NotificationSender) if n.startswith("send_")]
    missing = [n for n in required if not hasattr(CapturingNotifier, n)]
    assert not missing, f"CapturingNotifier is missing {missing}"


def test_the_configured_sender_can_send_a_withdrawal() -> None:
    """What the running server would actually call.

    get_notification_sender returns the Resend sender when EMAIL_PROVIDER is
    resend, and that is the object the endpoint reaches for.
    """
    from app.services.notifications import ResendNotificationSender

    assert hasattr(ResendNotificationSender, "send_withdrawal_request")
