"""Pre-deploy hardening: HSTS, Host validation, and production CORS origins.

These three share a failure mode: the safe value cannot be guessed at
development time, the development value is silently wrong in production, and
nothing at runtime complains. A service with a loopback CORS origin, no Host
validation and no HSTS starts cleanly and looks healthy.

So the tests here check the two halves that matter: that the production guards
actually refuse to start, and that development is left alone - a policy that
makes local work painful gets disabled, and then protects nothing.
"""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings

# Every required secret, so a Settings(...) here fails only on what is under
# test. _env_file=None keeps the developer's real .env out of these cases.
BASE = dict(
    _env_file=None,
    SECRET_KEY="x" * 32,
    BLIND_INDEX_PEPPER="y" * 32,
    OTP_PEPPER="z" * 32,
    SWEEP_TRIGGER_TOKEN="s" * 32,
    AUDIT_OVERSIGHT_TOKEN="a" * 32,
    SUPABASE_URL="https://placeholder.supabase.co",
    SUPABASE_ANON_KEY="anon",
    SUPABASE_SERVICE_ROLE_KEY="service",
)

PRODUCTION = dict(
    BASE,
    ENVIRONMENT="production",
    COOKIE_SECURE=True,
    EMAIL_PROVIDER="resend",
    RESEND_API_KEY="test-key",
    # Not a reserved TLD: the sender guard refuses those, and this fixture is
    # meant to be a configuration that SHOULD start.
    EMAIL_FROM="noreply@docflow-mail.co",
    # Obviously fake, correctly shaped: base64 of 32 bytes. Deterministic so a
    # failure is never about which key was generated, and transparently not a
    # real key so it cannot be mistaken for one.
    DOCUMENT_ENCRYPTION_KEY=base64.b64encode(b"0" * 32).decode(),
    ALLOWED_HOSTS=["api.docflow.example"],
    BACKEND_CORS_ORIGINS=["https://portal.docflow.example"],
    # Sent to employees by email, so production refuses loopback and http.
    CONSENT_PORTAL_URL="https://portal.docflow.example/consent",
    PASSWORD_RESET_URL="https://portal.docflow.example/reset-password",
    INVITE_PORTAL_URL="https://portal.docflow.example/invite",
    # No safe default: wrong either way in the wrong place, so production
    # requires an explicit choice rather than inheriting one.
    TRUST_PROXY_HEADERS=True,
    API_KEY_ENVIRONMENT="live",
)


# -----------------------------------------------------------------------------
# L-5: production CORS origins
# -----------------------------------------------------------------------------


def test_production_accepts_a_real_https_origin() -> None:
    settings = Settings(**PRODUCTION)
    assert settings.BACKEND_CORS_ORIGINS == ["https://portal.docflow.example"]


@pytest.mark.parametrize(
    "origins",
    [
        ["http://portal.docflow.example"],   # plaintext
        ["https://localhost:3000"],          # loopback by name
        ["https://127.0.0.1:3000"],          # loopback by address
        ["*"],                               # wildcard
        [],                                  # unset
    ],
)
def test_production_refuses_development_shaped_origins(origins) -> None:
    with pytest.raises(ValidationError):
        Settings(**{**PRODUCTION, "BACKEND_CORS_ORIGINS": origins})


def test_development_keeps_its_localhost_origin() -> None:
    """The guard must not reach outside production.

    The default is http://localhost:3000 precisely because that is right for a
    developer; rejecting it everywhere would mean the first thing anyone does is
    switch the check off.
    """
    settings = Settings(**BASE)
    assert settings.BACKEND_CORS_ORIGINS == ["http://localhost:3000"]


# -----------------------------------------------------------------------------
# M-6: Host validation
# -----------------------------------------------------------------------------


def test_production_requires_allowed_hosts() -> None:
    with pytest.raises(ValidationError):
        Settings(**{**PRODUCTION, "ALLOWED_HOSTS": []})


def test_production_refuses_a_wildcard_host() -> None:
    with pytest.raises(ValidationError):
        Settings(**{**PRODUCTION, "ALLOWED_HOSTS": ["*"]})


def test_allowed_hosts_accepts_a_comma_separated_string() -> None:
    """Environment variables arrive as one string, not as a list."""
    settings = Settings(
        **{**PRODUCTION, "ALLOWED_HOSTS": "api.docflow.example, www.docflow.example"}
    )
    assert settings.ALLOWED_HOSTS == ["api.docflow.example", "www.docflow.example"]


def test_host_validation_rejects_a_forged_host_header(monkeypatch) -> None:
    """The middleware is wired to the setting, not to a literal."""
    import app.main as main_module
    from app.core import config as config_module

    monkeypatch.setattr(
        config_module.settings, "ALLOWED_HOSTS", ["api.docflow.example"], raising=False
    )
    monkeypatch.setattr(
        main_module.settings, "ALLOWED_HOSTS", ["api.docflow.example"], raising=False
    )
    app = main_module.create_app()
    client = TestClient(app, base_url="http://api.docflow.example")

    assert client.get("/api/v1/health").status_code == 200
    forged = client.get("/api/v1/health", headers={"Host": "evil.example"})
    assert forged.status_code == 400, "a forged Host header was accepted"


# -----------------------------------------------------------------------------
# M-5: HSTS
# -----------------------------------------------------------------------------


def test_no_hsts_outside_production(client_app) -> None:
    """Sending HSTS in development pins localhost to HTTPS in the browser.

    That breaks every project on the machine, not just this one, and outlives
    the server that sent it - so its absence here is the feature.
    """
    response = client_app.get("/api/v1/health")
    assert response.status_code == 200
    assert "Strict-Transport-Security" not in response.headers


def test_hsts_is_sent_in_production(monkeypatch, client_app) -> None:
    from app.core import security_headers

    monkeypatch.setattr(
        security_headers.settings, "ENVIRONMENT", "production", raising=False
    )
    response = client_app.get("/api/v1/health")
    header = response.headers.get("Strict-Transport-Security")
    assert header is not None, "HSTS missing in production"
    assert "max-age=31536000" in header
    assert "includeSubDomains" in header
    # preload is a one-way commitment baked into browser binaries.
    assert "preload" not in header


def test_the_other_security_headers_are_unchanged(client_app) -> None:
    response = client_app.get("/api/v1/health")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "Content-Security-Policy" in response.headers


@pytest.fixture
def client_app() -> TestClient:
    from app.main import app

    return TestClient(app)


# -----------------------------------------------------------------------------
# The sender address
# -----------------------------------------------------------------------------
# A shared testing sender delivers only to the address that owns the provider
# account. Everything else is refused with a 403, which this codebase treats as
# permanent and reports as "The message could not be delivered."
#
# That is a nuisance in development and the worst shape of fault in production:
# every consent request to every employee fails, each failure looks isolated,
# and the service reports itself healthy. Consent is the step nothing proceeds
# without, so the product is down while appearing to work.


def test_production_refuses_the_shared_testing_sender() -> None:
    with pytest.raises(ValidationError) as refused:
        Settings(**{**PRODUCTION, "EMAIL_FROM": "onboarding@resend.dev"})
    assert "shared testing sender" in str(refused.value)


def test_the_guard_is_by_domain_not_by_exact_address() -> None:
    """Rejecting only the default string would leave every sibling address.

    noreply@resend.dev is not the documented default and fails in exactly the
    same way, because the domain - not the mailbox - is what cannot be verified.
    """
    with pytest.raises(ValidationError):
        Settings(**{**PRODUCTION, "EMAIL_FROM": "noreply@resend.dev"})


@pytest.mark.parametrize(
    "sender",
    [
        "noreply@docflow.example",   # RFC 2606 reserved
        "noreply@docflow.test",      # RFC 6761 reserved
        "noreply@docflow.invalid",   # RFC 2606 reserved
        "noreply@localhost",
    ],
)
def test_production_refuses_reserved_sender_domains(sender) -> None:
    """These exist so that they cannot receive or send mail."""
    with pytest.raises(ValidationError):
        Settings(**{**PRODUCTION, "EMAIL_FROM": sender})


def test_production_refuses_a_sender_that_is_not_an_address() -> None:
    with pytest.raises(ValidationError):
        Settings(**{**PRODUCTION, "EMAIL_FROM": "DocFlow"})


def test_production_accepts_a_verified_looking_sender() -> None:
    settings = Settings(**{**PRODUCTION, "EMAIL_FROM": "noreply@docflow-mail.co"})
    assert settings.EMAIL_FROM == "noreply@docflow-mail.co"


def test_the_display_name_form_is_understood() -> None:
    """'DocFlow <onboarding@resend.dev>' is the same mistake wearing a label."""
    with pytest.raises(ValidationError):
        Settings(**{**PRODUCTION, "EMAIL_FROM": "DocFlow <onboarding@resend.dev>"})

    ok = Settings(
        **{**PRODUCTION, "EMAIL_FROM": "DocFlow <noreply@docflow-mail.co>"}
    )
    assert ok.EMAIL_FROM == "DocFlow <noreply@docflow-mail.co>"


def test_development_keeps_the_shared_sender() -> None:
    """The default is right for development and must stay usable there.

    A guard that makes local work impossible is a guard someone switches off.
    """
    settings = Settings(**BASE)
    assert settings.EMAIL_FROM == "onboarding@resend.dev"
    assert settings.EMAIL_PROVIDER == "logging"


def test_the_guard_only_applies_to_the_resend_provider() -> None:
    """Production requires resend anyway, but the check should not fire early."""
    dev_like = Settings(**{**BASE, "EMAIL_FROM": "onboarding@resend.dev"})
    assert dev_like.EMAIL_FROM == "onboarding@resend.dev"


# -----------------------------------------------------------------------------
# The document master key
# -----------------------------------------------------------------------------
# Found the hard way: a live upload returned 500 because the key was absent.
# Every validation had passed - right company, right consent, valid PDF - and
# the request died at the encryption step with a message that named the missing
# setting and went only to the server log.


def test_production_requires_the_document_key() -> None:
    """Uploads are not an optional extra.

    They are the only route to a receiving company with no integration, so a
    deployment without a key has a core path that fails every time while the
    service reports itself healthy.
    """
    with pytest.raises(ValidationError) as refused:
        Settings(**{**PRODUCTION, "DOCUMENT_ENCRYPTION_KEY": None})
    assert "DOCUMENT_ENCRYPTION_KEY" in str(refused.value)


@pytest.mark.parametrize(
    "key",
    [
        "not base64!!",
        base64.b64encode(b"short").decode(),        # 5 bytes
        base64.b64encode(b"0" * 31).decode(),       # one byte short
        base64.b64encode(b"0" * 64).decode(),       # twice as long
    ],
)
def test_a_malformed_key_is_refused_in_any_environment(key) -> None:
    """A mistyped or truncated key cannot be spotted by reading it.

    It fails only when something tries to encrypt, which is a week later and in
    front of a customer. Checking the shape at boot turns a bad paste into a
    startup error naming the setting.
    """
    with pytest.raises(ValidationError):
        Settings(**{**BASE, "DOCUMENT_ENCRYPTION_KEY": key})


def test_development_does_not_require_a_document_key() -> None:
    """Absent means uploads are unavailable, which is fine locally."""
    settings = Settings(**BASE)
    assert settings.DOCUMENT_ENCRYPTION_KEY is None


def test_a_well_formed_key_is_accepted() -> None:
    key = base64.b64encode(b"1" * 32).decode()
    assert Settings(**{**BASE, "DOCUMENT_ENCRYPTION_KEY": key}).DOCUMENT_ENCRYPTION_KEY == key


# -----------------------------------------------------------------------------
# Secret material: placeholders and reuse
# -----------------------------------------------------------------------------


SECRET_NAMES = (
    "SECRET_KEY",
    "BLIND_INDEX_PEPPER",
    "OTP_PEPPER",
    "SWEEP_TRIGGER_TOKEN",
    "AUDIT_OVERSIGHT_TOKEN",
)


@pytest.mark.parametrize("name", SECRET_NAMES)
def test_a_placeholder_secret_is_refused_everywhere(name: str) -> None:
    """The failure the length check hides.

    .env.example ships every one of these as 'replace-me-with-...', which is
    comfortably over 32 characters. Before this guard, a deployment that copied
    the example and filled in only the database credentials would start, sign
    sessions with a value published in the repository, and look healthy.

    Not production-only. A placeholder is never a real secret, and a staging
    system signing with a public key is a staging system anyone can forge a
    session on.
    """
    with pytest.raises(ValidationError) as caught:
        Settings(**{**BASE, name: "replace-me-with-a-long-random-value-here"})

    assert name in str(caught.value)
    assert "placeholder" in str(caught.value)


def test_the_placeholder_check_is_not_fooled_by_case_or_spelling() -> None:
    for value in (
        "REPLACE-ME-with-a-long-random-value-xxxx",
        "changeme-but-still-long-enough-to-pass-32",
        "Change-Me-and-this-is-also-long-enough-xx",
    ):
        with pytest.raises(ValidationError):
            Settings(**{**BASE, "SECRET_KEY": value})


def test_a_real_looking_secret_is_accepted() -> None:
    """The guard must not reject values that merely look unusual."""
    Settings(**{**BASE, "SECRET_KEY": "x7Qv-replacement-parts-inventory-key-2026"})


@pytest.mark.parametrize("name", SECRET_NAMES[1:])
def test_reusing_one_secret_for_another_is_refused(name: str) -> None:
    """Prose said these were distinct; nothing enforced it.

    One value across SECRET_KEY and BLIND_INDEX_PEPPER means a single
    disclosure breaks session signing AND the blind index over every employee
    email - and the blind index is what stops the database revealing who is
    in it.
    """
    shared = "one-value-used-in-two-places-32-chars-xx"

    with pytest.raises(ValidationError) as caught:
        Settings(**{**BASE, "SECRET_KEY": shared, name: shared})

    assert "same value as" in str(caught.value)


# -----------------------------------------------------------------------------
# URLs an employee has to reach
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ("CONSENT_PORTAL_URL", "PASSWORD_RESET_URL", "INVITE_PORTAL_URL")
)
@pytest.mark.parametrize(
    "value",
    (
        "http://localhost:3000/consent",
        "https://localhost:3000/consent",
        "https://127.0.0.1/consent",
        "http://portal.docflow.example/consent",
    ),
)
def test_production_refuses_an_unreachable_employee_url(
    name: str, value: str
) -> None:
    """These are the only URLs that nobody on our side ever clicks.

    The request succeeds, the mail is delivered, and the recipient is the only
    one who sees a dead link - so nothing about using the product reveals the
    fault.
    """
    with pytest.raises(ValidationError) as caught:
        Settings(**{**PRODUCTION, name: value})

    assert name in str(caught.value)


def test_development_keeps_its_localhost_urls() -> None:
    """The defaults are correct for a developer and must stay usable."""
    dev = Settings(**BASE)
    assert dev.CONSENT_PORTAL_URL.startswith("http://localhost")
    assert dev.PASSWORD_RESET_URL.startswith("http://localhost")


# -----------------------------------------------------------------------------
# Settings with no safe default
# -----------------------------------------------------------------------------


def test_production_requires_an_explicit_proxy_decision() -> None:
    """Both values are wrong in the wrong place.

    Behind a proxy, false collapses every anonymous rate limit into one bucket
    keyed on the proxy's own address. Directly exposed, true lets any client
    spoof X-Forwarded-For and reset its own budget. Inheriting either is a
    guess.
    """
    without = {k: v for k, v in PRODUCTION.items() if k != "TRUST_PROXY_HEADERS"}

    with pytest.raises(ValidationError) as caught:
        Settings(**without)

    assert "TRUST_PROXY_HEADERS" in str(caught.value)


@pytest.mark.parametrize("choice", (True, False))
def test_either_explicit_proxy_choice_is_accepted(choice: bool) -> None:
    Settings(**{**PRODUCTION, "TRUST_PROXY_HEADERS": choice})


def test_production_refuses_test_prefixed_api_keys() -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(**{**PRODUCTION, "API_KEY_ENVIRONMENT": "test"})

    assert "API_KEY_ENVIRONMENT" in str(caught.value)


def test_production_refuses_hsts_disabled_by_zero() -> None:
    """Zero is a valid header value meaning "forget this policy".

    So the header is still sent and the protection is gone, which reads as
    configured.
    """
    with pytest.raises(ValidationError) as caught:
        Settings(**{**PRODUCTION, "HSTS_MAX_AGE_SECONDS": 0})

    assert "HSTS_MAX_AGE_SECONDS" in str(caught.value)


def test_the_production_fixture_still_starts() -> None:
    """The fixture is a deployment that SHOULD boot.

    It has broken four times now as guards landed, and each time it was the
    fixture describing a deployment that would have started and then failed.
    """
    assert Settings(**PRODUCTION).is_production


# -----------------------------------------------------------------------------
# Whether the session cookie can reach the API at all
# -----------------------------------------------------------------------------
# The deployment this guards against: the portal on vercel.app, the API on
# onrender.com. Each half is configured correctly on its own and nothing else
# here objects - but a browser will not attach a SameSite=Strict cookie to a
# request aimed at a different site, so sign-in appears to work and every
# request after it arrives anonymous. The user sees a login that bounces them
# straight back to the login page, with nothing wrong in any log.

SPLIT_SITES = dict(
    PRODUCTION,
    ALLOWED_HOSTS=["docflow-api.onrender.com"],
    BACKEND_CORS_ORIGINS=["https://docflow-portal.vercel.app"],
    CONSENT_PORTAL_URL="https://docflow-portal.vercel.app/consent",
    PASSWORD_RESET_URL="https://docflow-portal.vercel.app/reset-password",
    INVITE_PORTAL_URL="https://docflow-portal.vercel.app/invite",
)


def test_a_portal_on_another_site_is_refused_at_boot() -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(**SPLIT_SITES)

    message = str(caught.value)
    assert "different site" in message
    # The message has to name both ways out, or it just blocks the deploy.
    assert "rewrite" in message
    assert "COOKIE_SAMESITE=none" in message


def test_the_same_site_deployment_still_starts() -> None:
    """api.x and portal.x are one site, so Strict is delivered normally."""
    settings = Settings(**PRODUCTION)

    assert settings.COOKIE_SAMESITE == "strict"


def test_a_subdomain_split_is_not_treated_as_cross_site() -> None:
    settings = Settings(
        **dict(
            PRODUCTION,
            ALLOWED_HOSTS=["api.docflow.example"],
            BACKEND_CORS_ORIGINS=["https://app.docflow.example"],
            CONSENT_PORTAL_URL="https://app.docflow.example/consent",
            PASSWORD_RESET_URL="https://app.docflow.example/reset-password",
            INVITE_PORTAL_URL="https://app.docflow.example/invite",
        )
    )

    assert settings.ALLOWED_HOSTS == ["api.docflow.example"]


def test_the_split_is_allowed_when_the_portal_proxies_the_api() -> None:
    """The deployment the notes actually recommend.

    With the portal rewriting /api to this service, the browser only ever
    talks to the portal - so the cookie is first-party and Strict is right,
    however far apart the two deployments are. The guard cannot see how
    requests reach it, so this is declared rather than detected.

    Worth a test of its own because the first version of the guard refused
    this exact configuration: it compared the two hostnames, found them on
    different sites, and blocked the deployment it was written to support.
    """
    settings = Settings(**dict(SPLIT_SITES, PORTAL_PROXIES_API=True))

    assert settings.PORTAL_PROXIES_API is True
    assert settings.COOKIE_SAMESITE == "strict"


def test_the_guard_names_the_proxy_setting() -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(**SPLIT_SITES)

    assert "PORTAL_PROXIES_API=true" in str(caught.value)


def test_the_split_is_allowed_when_samesite_is_none() -> None:
    """A deliberate choice, with a cost the operator then owns: Safari and
    Firefox block it as a third-party cookie."""
    settings = Settings(**dict(SPLIT_SITES, COOKIE_SAMESITE="none"))

    assert settings.COOKIE_SAMESITE == "none"


def test_samesite_none_without_secure_is_refused() -> None:
    """A browser discards the combination, so it delivers nothing.

    Checked in DEVELOPMENT, not production: production already refuses
    COOKIE_SECURE=False on its own, so a production case here passed on the
    other validator's message and could not tell the two apart. A sabotage
    removing this check entirely left the test green.
    """
    with pytest.raises(ValidationError) as caught:
        Settings(**dict(BASE, COOKIE_SAMESITE="none", COOKIE_SECURE=False))

    assert "SameSite=None cookie that is not Secure" in str(caught.value)


def test_samesite_none_with_secure_is_fine_in_development() -> None:
    settings = Settings(**dict(BASE, COOKIE_SAMESITE="none", COOKIE_SECURE=True))

    assert settings.COOKIE_SAMESITE == "none"


def test_an_unknown_samesite_value_is_refused() -> None:
    with pytest.raises(ValidationError):
        Settings(**dict(PRODUCTION, COOKIE_SAMESITE="sometimes"))


def test_development_is_left_alone() -> None:
    """A policy that makes local work painful gets disabled, and then protects
    nothing. Locally the portal is on localhost and the API is too."""
    settings = Settings(**BASE)

    assert settings.COOKIE_SAMESITE == "strict"
    assert settings.BACKEND_CORS_ORIGINS == ["http://localhost:3000"]


def test_a_cross_site_development_config_is_still_allowed() -> None:
    """The same shape production refuses, outside production.

    The case above has no ALLOWED_HOSTS, so the guard returns early and the
    test cannot tell "skipped because development" from "skipped because
    there was nothing to compare" - a sabotage that made the guard run in
    every environment passed it. This one sets the hosts, so only the
    environment check can be what lets it through.
    """
    settings = Settings(
        **dict(
            BASE,
            ALLOWED_HOSTS=["docflow-api.onrender.com"],
            BACKEND_CORS_ORIGINS=["https://docflow-portal.vercel.app"],
        )
    )

    assert settings.ALLOWED_HOSTS == ["docflow-api.onrender.com"]


def test_the_cookie_carries_the_configured_samesite(monkeypatch) -> None:
    """The setting has to reach the Set-Cookie header, or it is decoration."""
    from app.core import sessions

    monkeypatch.setattr(sessions.settings, "COOKIE_SAMESITE", "none")
    monkeypatch.setattr(sessions.settings, "COOKIE_SECURE", True)

    attrs = sessions.cookie_settings("company_user")

    assert attrs["samesite"] == "none"
    assert attrs["secure"] is True


def test_the_cookie_is_strict_by_default(monkeypatch) -> None:
    from app.core import sessions

    monkeypatch.setattr(sessions.settings, "COOKIE_SAMESITE", "strict")

    assert sessions.cookie_settings("company_user")["samesite"] == "strict"


# -----------------------------------------------------------------------------
# The one permitted recipient
# -----------------------------------------------------------------------------
# A deployment with no verified sending domain cannot send mail at all: the
# provider's shared sender reaches only the account owner, so EMAIL_FROM on
# that domain is refused in production - every consent request would fail
# while the platform looked healthy.
#
# Naming one recipient says "this deployment is for me alone" and ENFORCES it:
# delivery to anybody else is refused by us, before the request, with a
# reason. The limitation that makes the shared sender tolerable stops
# depending on the provider happening to reject the rest.

SHARED_SENDER = dict(
    PRODUCTION,
    PORTAL_PROXIES_API=True,
    EMAIL_FROM="onboarding@resend.dev",
)


class _Accepted:
    """What the provider returns on a successful send."""

    status_code = 200

    @staticmethod
    def json() -> dict:
        return {"id": "msg_1"}


def _sender_recording_sends(monkeypatch, allowed: str):
    """A Resend sender whose HTTP call is captured rather than made."""
    from app.services import notifications

    monkeypatch.setattr(
        notifications.settings, "UNSAFE_STAGING_EMAIL_RECIPIENT", allowed
    )
    sender = notifications.ResendNotificationSender(api_key="test-key")
    sent: list[dict] = []

    def _post(payload: dict, headers: dict):
        sent.append(payload)
        return _Accepted()

    monkeypatch.setattr(sender, "_post", _post)
    return sender, sent


def test_the_shared_sender_is_still_refused_by_default() -> None:
    """Nothing about this change weakens the default."""
    with pytest.raises(ValidationError) as caught:
        Settings(**SHARED_SENDER)

    assert "shared testing sender" in str(caught.value)


def test_naming_one_recipient_permits_the_shared_sender() -> None:
    settings = Settings(
        **dict(SHARED_SENDER, UNSAFE_STAGING_EMAIL_RECIPIENT="me@example.com")
    )

    assert settings.EMAIL_FROM == "onboarding@resend.dev"
    assert settings.UNSAFE_STAGING_EMAIL_RECIPIENT == "me@example.com"


def test_a_reserved_sender_domain_is_refused_even_so() -> None:
    """The opt-in narrows one check; it does not switch the guard off.

    A reserved TLD cannot send or receive mail at all, which naming a
    recipient does nothing to change.
    """
    with pytest.raises(ValidationError) as caught:
        Settings(
            **dict(
                PRODUCTION,
                PORTAL_PROXIES_API=True,
                EMAIL_FROM="noreply@docflow.test",
                UNSAFE_STAGING_EMAIL_RECIPIENT="me@example.com",
            )
        )

    assert "reserved domain" in str(caught.value)


def test_every_other_production_guard_still_applies() -> None:
    """The deployment is still ENVIRONMENT=production, so the rest hold.

    This is the point of doing it this way rather than ENVIRONMENT=staging,
    which skips all of them - including the one that permits the logging
    sender, and so writes OTPs to the log.
    """
    base = dict(SHARED_SENDER, UNSAFE_STAGING_EMAIL_RECIPIENT="me@example.com")

    for broken, needle in (
        (dict(base, COOKIE_SECURE=False), "COOKIE_SECURE"),
        (dict(base, ALLOWED_HOSTS=[]), "ALLOWED_HOSTS"),
        (dict(base, API_KEY_ENVIRONMENT="test"), "API_KEY_ENVIRONMENT"),
        (dict(base, HSTS_MAX_AGE_SECONDS=0), "HSTS"),
        (
            dict(base, CONSENT_PORTAL_URL="http://localhost:3000/consent"),
            "CONSENT_PORTAL_URL",
        ),
    ):
        with pytest.raises(ValidationError) as caught:
            Settings(**broken)
        assert needle in str(caught.value)


@pytest.mark.parametrize("value", ["not-an-address", "two addr@example.com"])
def test_a_malformed_recipient_is_refused(value: str) -> None:
    """A value matching no recipient turns "only me" into "nobody", which is
    the same fault reached from the other side."""
    with pytest.raises(ValidationError) as caught:
        Settings(**dict(SHARED_SENDER, UNSAFE_STAGING_EMAIL_RECIPIENT=value))

    assert "single email address" in str(caught.value)


def test_it_is_refused_with_the_logging_sender() -> None:
    """Restricting the recipient of a sender that delivers nothing, and writes
    OTPs to the log, protects nobody."""
    with pytest.raises(ValidationError) as caught:
        Settings(
            **dict(
                BASE,
                EMAIL_PROVIDER="logging",
                UNSAFE_STAGING_EMAIL_RECIPIENT="me@example.com",
            )
        )

    assert "logging sender" in str(caught.value)


def test_the_sender_refuses_any_other_recipient(monkeypatch) -> None:
    """The enforcement, not just the permission.

    Without this the setting would only unlock the shared sender and leave
    the restriction to the provider - the arrangement the original guard
    called out as the worst shape a fault can take.
    """
    from app.services import notifications

    sender, sent = _sender_recording_sends(monkeypatch, "me@example.com")

    with pytest.raises(notifications.NotificationError) as caught:
        sender.send_otp(
            email="somebody.else@example.com", otp="123456", expires_in_minutes=10
        )

    assert caught.value.permanent is True
    # Refused BEFORE the request, so nothing went anywhere.
    assert sent == []


def test_the_sender_still_delivers_to_the_named_address(monkeypatch) -> None:
    sender, sent = _sender_recording_sends(monkeypatch, "me@example.com")

    sender.send_otp(email="ME@example.com", otp="123456", expires_in_minutes=10)

    # Case-insensitively: an address is not case sensitive in practice, and a
    # deployment refusing "ME@" while allowing "me@" would be a puzzle rather
    # than a protection.
    assert len(sent) == 1
    assert sent[0]["to"] == ["ME@example.com"]


def test_unrestricted_deployments_are_unaffected(monkeypatch) -> None:
    sender, sent = _sender_recording_sends(monkeypatch, "")

    sender.send_otp(email="anyone@example.com", otp="123456", expires_in_minutes=10)

    assert len(sent) == 1


def test_the_restriction_is_announced_at_startup(monkeypatch, caplog) -> None:
    """Every start, because the deployment that has been running a month is
    the one whose operator has forgotten."""
    import logging as _logging

    from app import main as app_main

    monkeypatch.setattr(
        app_main.settings, "UNSAFE_STAGING_EMAIL_RECIPIENT", "me@example.com"
    )

    with caplog.at_level(_logging.WARNING):
        app_main._warn_about_degraded_email()

    assert "EMAIL IS RESTRICTED" in caplog.text
    # Masked: still somebody's address, and the rule against personal data in
    # logs has no exception for the operator's own.
    assert "me@example.com" not in caplog.text


def test_nothing_is_announced_when_unrestricted(monkeypatch, caplog) -> None:
    import logging as _logging

    from app import main as app_main

    monkeypatch.setattr(app_main.settings, "UNSAFE_STAGING_EMAIL_RECIPIENT", "")

    with caplog.at_level(_logging.WARNING):
        app_main._warn_about_degraded_email()

    assert "EMAIL IS RESTRICTED" not in caplog.text
