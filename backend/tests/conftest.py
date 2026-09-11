"""Test environment bootstrap.

Sets placeholder configuration BEFORE app modules import, so the suite runs
without a .env file and without touching any real Supabase project. Argon2 cost
is lowered here only - never in application defaults - so the suite stays fast.
"""

import os

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("SECRET_KEY", "test-only-secret-key-at-least-32-characters-long")
os.environ.setdefault("BLIND_INDEX_PEPPER", "test-only-pepper-at-least-32-characters-x")
os.environ.setdefault("SUPABASE_URL", "https://placeholder.supabase.co")
os.environ.setdefault("SUPABASE_ANON_KEY", "placeholder")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "placeholder")
os.environ.setdefault("BACKEND_CORS_ORIGINS", "http://localhost:3000")
os.environ.setdefault("API_KEY_ENVIRONMENT", "test")
os.environ.setdefault("OTP_PEPPER", "test-only-otp-pepper-at-least-32-chars-xx")
os.environ.setdefault("SWEEP_TRIGGER_TOKEN", "test-only-sweep-trigger-token-32-chars-xx")
os.environ.setdefault("AUDIT_OVERSIGHT_TOKEN", "test-only-oversight-token-at-least-32-ch")
# Email: pin these so the suite is hermetic. Environment variables take
# precedence over .env, so setting them here stops a developer's real Resend
# key from leaking into tests - which previously made two tests pass only
# because the key happened to be absent.
os.environ.setdefault("EMAIL_PROVIDER", "logging")
os.environ.setdefault("RESEND_API_KEY", "")
# Fast Argon2 parameters for tests only.
os.environ.setdefault("ARGON2_TIME_COST", "1")
os.environ.setdefault("ARGON2_MEMORY_COST_KIB", "8192")

import pytest  # noqa: E402

from tests.schema_rules import VIOLATIONS  # noqa: E402


@pytest.fixture(autouse=True)
def no_swallowed_constraint_violations():
    """Fail any test whose code wrote a row the real database would reject.

    Raising from the stub is not enough on its own. AuditService deliberately
    swallows write failures, so that a broken audit backend cannot block a
    consent decision - correct in production, blinding in tests. It is exactly
    how the missing-actor_id bug survived four build steps: every audit write
    was being rejected by PostgreSQL and every test still passed.

    Checking the recorded violations after each test closes that gap, so a
    swallowed constraint violation fails the build where it is written rather
    than surfacing in staging.
    """
    VIOLATIONS.clear()
    yield
    if VIOLATIONS:
        recorded = list(VIOLATIONS)
        VIOLATIONS.clear()
        details = "\n  - ".join(recorded)
        raise AssertionError(
            f"Code wrote {len(recorded)} row(s) the database would reject:"
            f"\n  - {details}"
        )


@pytest.fixture(autouse=True)
def _reset_rate_limiters():
    """Stop one test's rate-limit budget affecting the next.

    The limiters are module-level singletons shared by every test in the
    process, so a test that deliberately exhausts a budget was changing the
    outcome of unrelated tests that happened to run after it.
    """
    from app.core.rate_limit import reset_all_limiters

    reset_all_limiters()
    yield
    reset_all_limiters()
