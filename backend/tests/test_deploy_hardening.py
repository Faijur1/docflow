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
    ALLOWED_HOSTS=["api.docflow.example"],
    BACKEND_CORS_ORIGINS=["https://portal.docflow.example"],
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
