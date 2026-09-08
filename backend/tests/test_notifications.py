"""Email sender tests.

No network access: a stub httpx transport records what would have been sent and
returns whatever status the test asks for. That lets retry behaviour, secret
hygiene, and message content all be asserted without a Resend account.
"""

from __future__ import annotations

import logging

import httpx
import pytest

from app.services.email_templates import consent_request_email, otp_email
from app.services.notifications import (
    LoggingNotificationSender,
    NotificationError,
    ResendNotificationSender,
)

# Deliberately NOT shaped like a real Resend key (which start "re_"). A
# realistic-looking fake trips secret scanners - including GitHub push
# protection - and trains people to wave away the one alert that matters.
API_KEY = "fake-test-key-not-a-real-credential"


def _client(responses: list[int | Exception]) -> tuple[httpx.Client, list[httpx.Request]]:
    """An httpx client returning the given statuses in order."""
    seen: list[httpx.Request] = []
    remaining = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        outcome = remaining.pop(0) if remaining else 200
        if isinstance(outcome, Exception):
            raise outcome
        body = {"id": "msg_abc123"} if outcome < 300 else {"message": "nope"}
        return httpx.Response(outcome, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    """Retry backoff sleeps for real; tests should not."""
    monkeypatch.setattr("app.services.notifications.time.sleep", lambda _s: None)


def _sender(responses: list[int | Exception]):
    client, seen = _client(responses)
    return ResendNotificationSender(API_KEY, client=client), seen


# -----------------------------------------------------------------------------
# Message content
# -----------------------------------------------------------------------------


def test_consent_email_names_both_companies_correctly() -> None:
    """The requester and the holder are different parties and must not be swapped."""
    content = consent_request_email(
        employee_name="Asha Menon",
        from_company="Old Employer Pvt Ltd",
        to_company="New Employer Pvt Ltd",
        consent_url="https://portal.example/consent/abc",
    )
    # "<new> has asked to receive ... from <old>"
    assert "New Employer Pvt Ltd has asked to receive" in content.text
    assert "from\nOld Employer Pvt Ltd" in content.text or "Old Employer Pvt Ltd" in content.text
    assert content.text.index("New Employer") < content.text.index("Old Employer")


def test_consent_email_carries_no_otp() -> None:
    """The link and the code are separate factors and travel separately."""
    content = consent_request_email(
        employee_name="Asha Menon", from_company="Old Co", to_company="New Co",
        consent_url="https://portal.example/consent/abc",
    )
    assert "one-time password" in content.text  # mentions it
    assert "123456" not in content.text          # but never carries one


def test_otp_email_carries_no_link_or_company() -> None:
    """A code intercepted alone must reveal nothing about the request."""
    content = otp_email(otp="482915", expires_in_minutes=10)
    assert "482915" in content.text
    assert "http" not in content.text
    assert "consent/" not in content.text


def test_templates_escape_company_names() -> None:
    """A company name is attacker-influenced text rendered into HTML."""
    content = consent_request_email(
        employee_name="Asha", from_company="<script>alert(1)</script>",
        to_company="New Co", consent_url="https://portal.example/consent/abc",
    )
    assert "<script>" not in content.html
    assert "&lt;script&gt;" in content.html


def test_emails_contain_no_tracking() -> None:
    """A consent notice must not report the data principal's behaviour back."""
    for content in (
        consent_request_email(employee_name="A", from_company="B", to_company="C",
                              consent_url="https://p.example/c/x"),
        otp_email(otp="111111", expires_in_minutes=10),
    ):
        assert "<img" not in content.html
        assert "track" not in content.html.lower()


# -----------------------------------------------------------------------------
# Transport
# -----------------------------------------------------------------------------


def test_successful_send_posts_once(monkeypatch) -> None:
    sender, seen = _sender([200])
    sender.send_otp(email="asha@mail.example", otp="482915", expires_in_minutes=10)

    assert len(seen) == 1
    assert str(seen[0].url) == "https://api.resend.com/emails"
    assert seen[0].headers["Authorization"] == f"Bearer {API_KEY}"


def test_transient_failure_is_retried_then_succeeds() -> None:
    sender, seen = _sender([503, 429, 200])
    sender.send_otp(email="asha@mail.example", otp="482915", expires_in_minutes=10)
    assert len(seen) == 3


def test_network_error_is_retried() -> None:
    sender, seen = _sender([httpx.ConnectError("boom"), 200])
    sender.send_otp(email="asha@mail.example", otp="482915", expires_in_minutes=10)
    assert len(seen) == 2


def test_permanent_failure_is_not_retried() -> None:
    """A 4xx means the request is wrong; retrying only burns the rate budget."""
    sender, seen = _sender([422, 200])

    with pytest.raises(NotificationError) as exc:
        sender.send_otp(email="bad", otp="482915", expires_in_minutes=10)

    assert exc.value.permanent is True
    assert len(seen) == 1


def test_retries_are_bounded() -> None:
    from app.core.config import settings

    sender, seen = _sender([503] * 10)
    with pytest.raises(NotificationError):
        sender.send_otp(email="asha@mail.example", otp="482915", expires_in_minutes=10)

    assert len(seen) == settings.EMAIL_MAX_RETRIES + 1


def test_missing_api_key_is_refused(monkeypatch) -> None:
    """With no key configured anywhere, construction must fail loudly."""
    import app.services.notifications as notifications

    monkeypatch.setattr(notifications.settings, "RESEND_API_KEY", None)
    with pytest.raises(RuntimeError, match="RESEND_API_KEY"):
        ResendNotificationSender("")


# -----------------------------------------------------------------------------
# Secret and PII hygiene
# -----------------------------------------------------------------------------


def test_nothing_secret_is_logged_on_success(caplog) -> None:
    sender, _seen = _sender([200])
    with caplog.at_level(logging.DEBUG):
        sender.send_otp(email="asha@mail.example", otp="482915", expires_in_minutes=10)

    logged = caplog.text
    assert API_KEY not in logged
    assert "482915" not in logged
    assert "asha@mail.example" not in logged
    assert "a***@m***.example" in logged   # masked recipient only
    assert "msg_abc123" in logged          # opaque message id is fine


def test_nothing_secret_is_logged_on_failure(caplog) -> None:
    sender, _seen = _sender([500, 500, 500])
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(NotificationError):
            sender.send_otp(
                email="asha@mail.example", otp="482915", expires_in_minutes=10
            )

    logged = caplog.text
    assert API_KEY not in logged
    assert "482915" not in logged
    assert "asha@mail.example" not in logged


def test_consent_url_is_never_logged(caplog) -> None:
    """The consent token is a bearer capability sitting inside that URL."""
    sender, _seen = _sender([200])
    url = "https://portal.example/consent/SuperSecretTokenValue1234567890abcdefg"

    with caplog.at_level(logging.DEBUG):
        sender.send_consent_request(
            email="asha@mail.example", employee_name="Asha Menon",
            consent_url=url, from_company="Old Co", to_company="New Co",
        )

    assert "SuperSecretTokenValue" not in caplog.text


def test_error_carries_no_message_content() -> None:
    """NotificationError is logged and returned, so it must stay empty of PII."""
    sender, _seen = _sender([422])
    with pytest.raises(NotificationError) as exc:
        sender.send_consent_request(
            email="asha@mail.example", employee_name="Asha Menon",
            consent_url="https://portal.example/consent/secret",
            from_company="Old Co", to_company="New Co",
        )
    text = str(exc.value)
    assert "asha@mail.example" not in text
    assert "secret" not in text


# -----------------------------------------------------------------------------
# Provider selection and fail-closed posture
# -----------------------------------------------------------------------------


def test_logging_sender_refuses_production(monkeypatch) -> None:
    import app.services.notifications as notifications

    monkeypatch.setattr(notifications.settings, "ENVIRONMENT", "production")
    with pytest.raises(RuntimeError, match="must not"):
        LoggingNotificationSender()


def test_selection_follows_the_env_var(monkeypatch) -> None:
    import app.services.notifications as notifications

    monkeypatch.setattr(notifications.settings, "EMAIL_PROVIDER", "logging")
    assert isinstance(notifications.get_notification_sender(), LoggingNotificationSender)

    monkeypatch.setattr(notifications.settings, "EMAIL_PROVIDER", "resend")
    monkeypatch.setattr(notifications.settings, "RESEND_API_KEY", API_KEY)
    assert isinstance(notifications.get_notification_sender(), ResendNotificationSender)


def test_production_with_logging_provider_is_rejected_at_config_load() -> None:
    """Fail closed at boot, not when an employee is waiting on a link."""
    from app.core.config import Settings

    base = dict(
        SECRET_KEY="x" * 40, BLIND_INDEX_PEPPER="y" * 40, OTP_PEPPER="z" * 40,
        SWEEP_TRIGGER_TOKEN="s" * 40, AUDIT_OVERSIGHT_TOKEN="o" * 40,
        SUPABASE_URL="https://p.supabase.co", SUPABASE_ANON_KEY="a",
        SUPABASE_SERVICE_ROLE_KEY="b",
    )

    with pytest.raises(ValueError, match="EMAIL_PROVIDER"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            EMAIL_PROVIDER="logging",
            **base,
        )


def test_resend_without_api_key_is_rejected_at_config_load() -> None:
    from app.core.config import Settings

    base = dict(
        SECRET_KEY="x" * 40, BLIND_INDEX_PEPPER="y" * 40, OTP_PEPPER="z" * 40,
        SWEEP_TRIGGER_TOKEN="s" * 40, AUDIT_OVERSIGHT_TOKEN="o" * 40,
        SUPABASE_URL="https://p.supabase.co", SUPABASE_ANON_KEY="a",
        SUPABASE_SERVICE_ROLE_KEY="b",
    )

    with pytest.raises(ValueError, match="RESEND_API_KEY"):
        Settings(
            _env_file=None,
            ENVIRONMENT="staging",
            EMAIL_PROVIDER="resend",
            RESEND_API_KEY=None,
            **base,
        )
