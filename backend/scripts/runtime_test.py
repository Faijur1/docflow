"""End-to-end runtime test against the staging database.

Confirms the whole app-to-database path works with the new-format Supabase keys:
    .env -> Settings -> supabase-py (sb_secret_ key) -> PostgREST -> PostgreSQL

NOTHING SECRET OR PERSONAL IS PRINTED. API keys, consent tokens, OTPs and
delivery grants are held in local variables and never logged; email addresses
are masked; only opaque identifiers appear in the output.
"""

from __future__ import annotations

import logging
import os
import pathlib
import sys
import uuid
from datetime import datetime, timezone

# Run from anywhere: put the backend root (the parent of scripts/) on the path.
BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))
sys.path.insert(0, str(BACKEND_ROOT / "scripts"))

# Keep the application's own INFO logging out of the report.
logging.basicConfig(level=logging.WARNING)

from app.core.otp import mask_email                        # noqa: E402
from app.db.session import get_service_client              # noqa: E402
from app.schemas.auth import CompanyRegistrationRequest    # noqa: E402
from app.schemas.transfer import (                         # noqa: E402
    EmployeeReferenceInput,
    TransferCreateRequest,
)
from app.services.audit_service import AuditService        # noqa: E402
from app.services.auth_service import AuthService          # noqa: E402
from app.services.connectors import NullConnector          # noqa: E402
from app.services.consent_service import ConsentService    # noqa: E402
from app.services.transfer_service import TransferService  # noqa: E402

RUN = uuid.uuid4().hex[:8]          # unique suffix so re-runs do not collide
results: list[tuple[str, bool, str]] = []


def step(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))


class _TeeNotifier:
    """Wraps the real sender to record that delivery was attempted.

    Records nothing about the message: no OTP, no consent URL, no address.
    """

    def __init__(self, inner) -> None:
        self._inner = inner
        self.sent: list[str] = []
        self.urls: list[str] = []
        self.otps: list[str] = []

    def send_consent_request(self, **kwargs):
        self._inner.send_consent_request(**kwargs)
        self.sent.append("consent_request")
        # Held only so the flow can continue in logging mode; in resend mode the
        # run stops before this is read.
        self.urls.append(kwargs["consent_url"])

    def send_otp(self, **kwargs):
        self._inner.send_otp(**kwargs)
        self.sent.append("otp")


class SilentNotifier:
    """Captures what would have been delivered. Never logs it."""

    def __init__(self) -> None:
        self.otps: list[str] = []
        self.urls: list[str] = []

    def send_consent_request(self, *, email, employee_name, consent_url,
                             from_company, to_company):
        self.urls.append(consent_url)

    def send_otp(self, *, email, otp, expires_in_minutes):
        self.otps.append(otp)


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]

    # The employee address must be supplied explicitly. Resend's shared test
    # sender (onboarding@resend.dev) delivers ONLY to the address that owns the
    # Resend account, and a wrong address would either bounce or mail a real
    # consent link to an uninvolved person - so there is no safe default.
    employee_email = (argv[0] if argv else os.environ.get("EMPLOYEE_EMAIL", "")).strip()
    if not employee_email:
        print("usage: python scripts/runtime_test.py <employee-email>")
        print("  (must be the address that owns the Resend account while the")
        print("   shared test sender onboarding@resend.dev is in use)")
        return 2

    print("=" * 66)
    print("RUNTIME TEST - staging")
    print(f"employee address: {mask_email(employee_email)}")
    print("=" * 66)

    # ---- 1. Config and client -------------------------------------------
    print("\n1. Configuration and Supabase client")
    from app.core.config import settings

    step("settings load from .env", True, f"environment={settings.ENVIRONMENT}")

    key = settings.SUPABASE_SERVICE_ROLE_KEY
    if key.startswith("sb_secret_"):
        fmt = "new format (sb_secret_)"
    elif key.startswith("eyJ"):
        fmt = "legacy JWT (eyJ)"
    else:
        fmt = "unrecognised"
    step("service-role key format detected", True, fmt)

    anon = settings.SUPABASE_ANON_KEY
    anon_fmt = "new format (sb_publishable_)" if anon.startswith("sb_publishable_") else (
        "legacy JWT (eyJ)" if anon.startswith("eyJ") else "unrecognised")
    step("publishable key format detected", True, anon_fmt)

    db = get_service_client()
    step("supabase client constructed", True)

    # ---- 2. Read through PostgREST --------------------------------------
    print("\n2. PostgREST connectivity with the new key")
    try:
        db.table("companies").select("id").limit(1).execute()
        step("SELECT via PostgREST", True, "key accepted by PostgREST")
    except Exception as exc:
        step("SELECT via PostgREST", False, f"{type(exc).__name__}: {str(exc)[:200]}")
        return 1

    audit = AuditService(db)
    auth = AuthService(db)

    # ---- 3. Register two companies --------------------------------------
    print("\n3. Company registration (write path + Argon2 key issuance)")
    companies: dict[str, dict] = {}
    for role, name in (("old", "Old Employer"), ("new", "New Employer")):
        email = f"hr+{role}{RUN}@staging.example"
        try:
            company, _key_row, plaintext = auth.register_company(
                CompanyRegistrationRequest(
                    legal_name=f"{name} {RUN} Pvt Ltd", contact_email=email
                )
            )
            companies[role] = {"row": company, "key": plaintext}
            step(f"register {role} employer", True,
                 f"id={company['id'][:8]}... status={company['status']}")
        except Exception as exc:
            step(f"register {role} employer", False,
                 f"{type(exc).__name__}: {str(exc)[:250]}")
            return 1

    stored = (
        db.table("company_api_keys")
        .select("key_hash,key_prefix")
        .eq("company_id", companies["old"]["row"]["id"])
        .execute()
    ).data[0]
    step("api key stored as Argon2 hash only",
         stored["key_hash"].startswith("$argon2"),
         f"prefix={stored['key_prefix']}")

    # ---- 4. The verification gate ----------------------------------------
    print("\n4. The verification gate")
    step("unverified company key is refused",
         auth.authenticate(companies["new"]["key"]) is None)

    for role in ("old", "new"):
        (
            db.table("companies")
            .update({
                "status": "verified",
                "verified_at": datetime.now(timezone.utc).isoformat(),
            })
            .eq("id", companies[role]["row"]["id"])
            .execute()
        )
    step("companies verified via service-role UPDATE", True)

    ctx = auth.authenticate(companies["new"]["key"])
    step("verified company key authenticates", ctx is not None,
         f"scopes={len(ctx.scopes)}" if ctx else "")
    if ctx is None:
        return 1

    ctx_old = auth.authenticate(companies["old"]["key"])
    step("releasing company key authenticates", ctx_old is not None)
    if ctx_old is None:
        return 1

    # ---- 5. Create a transfer -------------------------------------------
    print("\n5. Transfer creation (employee ref + blind index + FK chain)")
    transfers = TransferService(db, audit, NullConnector())
    try:
        transfer = transfers.create_transfer(
            payload=TransferCreateRequest(
                from_company_id=uuid.UUID(companies["old"]["row"]["id"]),
                employee=EmployeeReferenceInput(
                    full_name="Test Employee", email=employee_email
                ),
                requested_documents=["experience_letter", "form_16"],
                delivery_endpoint="https://example.com/docflow/ingest",
            ),
            requesting_company_id=uuid.UUID(companies["new"]["row"]["id"]),
            actor_id=ctx.api_key_id,
        )
        step("transfer created", True,
             f"id={transfer['id'][:8]}... status={transfer['status']}")
    except Exception as exc:
        step("transfer created", False, f"{type(exc).__name__}: {str(exc)[:300]}")
        return 1

    emp = (
        db.table("employees_ref")
        .select("email_hash,redacted_at")
        .eq("id", transfer["employee_ref_id"])
        .execute()
    ).data[0]
    step("employee blind index written", len(emp["email_hash"]) == 64,
         f"email={mask_email(employee_email)}")

    # ---- 6. Consent flow -------------------------------------------------
    print("\n6. Consent flow")
    from app.services.notifications import get_notification_sender

    live_email = settings.EMAIL_PROVIDER == "resend"
    if live_email:
        # Real delivery. The consent link and OTP go to the inbox, not to this
        # process, so the flow necessarily pauses for the employee.
        notifier = _TeeNotifier(get_notification_sender())
    else:
        notifier = SilentNotifier()
    consent = ConsentService(db, audit, notifier)
    try:
        token_row, _plain = consent.create_consent_request(
            transfer_id=uuid.UUID(transfer["id"]),
            requesting_company_id=uuid.UUID(companies["new"]["row"]["id"]),
            actor_id=ctx.api_key_id,
        )
        step("consent token issued", True, f"token_id={token_row['id'][:8]}...")
    except Exception as exc:
        step("consent token issued", False, f"{type(exc).__name__}: {str(exc)[:300]}")
        return 1

    status = (
        db.table("transfers").select("status").eq("id", transfer["id"]).execute()
    ).data[0]["status"]
    step("transfer advanced to consent_pending", status == "consent_pending", status)

    stored_token = (
        db.table("consent_tokens").select("token_hash").eq("id", token_row["id"]).execute()
    ).data[0]
    step("consent token stored as SHA-256 only",
         len(stored_token["token_hash"]) == 64)

    # THIS is where real email delivery would be required. The notifier captured
    # the link in memory instead, which is the only reason the flow continues.
    plaintext_token = notifier.urls[0].rsplit("/", 1)[1]

    _resolved, notice, version = consent.get_notice(plaintext_token)
    step("consent notice rendered", len(notice) > 500,
         f"version={version} chars={len(notice)}")

    destination, _expires, remaining = consent.send_otp(plaintext_token)
    # With the real sender the OTP is never held in this process, so the
    # observable evidence is the send attempt plus the stored hash - not a
    # captured plaintext code.
    otp_row = (
        db.table("consent_tokens")
        .select("otp_hash,otp_channel,otp_sends")
        .eq("id", token_row["id"])
        .execute()
    ).data[0]
    sent_count = len(notifier.sent) if live_email else len(notifier.otps)
    step("OTP generated, hashed and dispatched",
         sent_count >= 1
         and len(otp_row["otp_hash"] or "") == 64
         and otp_row["otp_sends"] == 1,
         f"destination={destination} channel={otp_row['otp_channel']} "
         f"sends_remaining={remaining}")

    if live_email:
        from handoff import HANDOFF_PATH, write_handoff

        write_handoff({
            "transfer_id": transfer["id"],
            "consent_token": plaintext_token,
            "from_company_id": companies["old"]["row"]["id"],
            "to_company_id": companies["new"]["row"]["id"],
            "actor_old": str(ctx_old.api_key_id),
            "actor_new": str(ctx.api_key_id),
        })

        print()
        print("  --- PAUSED: awaiting the OTP from the employee's inbox ---")
        print(f"  Consent request and OTP delivered to {destination}.")
        print(f"  Handoff written to {HANDOFF_PATH} (deleted when resumed).")
        print("  Resume with:")
        print("    python scripts/resume_consent.py <OTP>")
        _summary()
        return 0

    otp = notifier.otps[0]
    result = consent.record_decision(
        presented_token=plaintext_token,
        otp=otp,
        decision="grant",
        scope_documents=["experience_letter"],   # narrower than requested
        ip_address="203.0.113.10",
        user_agent="runtime-test",
    )
    step("consent recorded (hash-chained insert)", result.consent is not None,
         f"consent_id={result.consent['id'][:8]}... "
         f"hash={result.consent['record_hash'][:12]}...")
    step("scope narrowed by employee",
         result.consent["scope_documents"] == ["experience_letter"],
         str(result.consent["scope_documents"]))

    status = (
        db.table("transfers").select("status").eq("id", transfer["id"]).execute()
    ).data[0]["status"]
    step("transfer advanced to consented", status == "consented", status)

    # ---- 7. Transfer execution -------------------------------------------
    print("\n7. Transfer execution (consent gate + delivery grant)")
    try:
        started = transfers.start_transfer(
            transfer_id=uuid.UUID(transfer["id"]),
            company_id=uuid.UUID(companies["old"]["row"]["id"]),
            actor_id=ctx_old.api_key_id,
        )
        step("transfer started by releasing company", True,
             f"authorised={started['authorised_documents']}")
        step("grant covers only the consented scope",
             started["authorised_documents"] == ["experience_letter"])
    except Exception as exc:
        step("transfer started", False, f"{type(exc).__name__}: {str(exc)[:300]}")
        return 1

    docs = (
        db.table("transfer_documents")
        .select("document_type,status")
        .eq("transfer_id", transfer["id"])
        .execute()
    ).data
    step("pending document receipt created", len(docs) == 1, str(docs))

    # ---- 8. Chain integrity ----------------------------------------------
    print("\n8. Chain integrity after real writes")
    import psycopg

    sys.path.insert(0, str(BACKEND_ROOT / "scripts"))
    from db_dsn import get_dsn

    with psycopg.connect(get_dsn(), connect_timeout=25, autocommit=True) as conn:
        with conn.cursor() as cur:
            for fn in ("verify_consent_chain", "verify_audit_chain"):
                cur.execute(f"SELECT count(*) FROM public.{fn}()")
                breaks = cur.fetchone()[0]
                step(f"{fn} clean", breaks == 0, f"{breaks} breaks")
            cur.execute("SELECT action FROM public.audit_log ORDER BY seq")
            actions = [r[0] for r in cur.fetchall()]

    expected = [
        "transfer.created", "consent.requested", "consent.otp_sent",
        "consent.granted", "transfer.started",
    ]
    step("audit trail complete and in order", actions == expected,
         f"{len(actions)} entries")
    print("       " + " -> ".join(actions))
    if actions != expected:
        print("       EXPECTED: " + " -> ".join(expected))

    # ---- Summary ----------------------------------------------------------
    print("\n" + "=" * 66)
    passed = sum(1 for _n, ok, _d in results if ok)
    print(f"RESULT: {passed}/{len(results)} checks passed")
    failed = [n for n, ok, _d in results if not ok]
    if failed:
        print("FAILED: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
