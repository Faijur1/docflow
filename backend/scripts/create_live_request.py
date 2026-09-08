"""Create one real consent request for a live click-through.

    python scripts/create_live_request.py <employee-email>

Sends exactly ONE email: the consent link. The one-time password is sent later,
when the employee clicks "Continue to verify" in the portal - that call belongs
to the flow under test and must not be short-circuited here.

Prints the portal URL, which contains a live consent token. That token is a
bearer capability for a real consent decision, so it is printed only because the
operator running this script is the employee in the test. It expires with the
token and is single-use.
"""

from __future__ import annotations

import logging
import pathlib
import sys
import uuid
from datetime import datetime, timezone

BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))
sys.path.insert(0, str(BACKEND_ROOT / "scripts"))

logging.basicConfig(level=logging.WARNING)

from app.core.config import settings                       # noqa: E402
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
from app.services.notifications import get_notification_sender  # noqa: E402
from app.services.transfer_service import TransferService  # noqa: E402


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python scripts/create_live_request.py <employee-email>")
        return 2

    employee_email = argv[0].strip()
    run = uuid.uuid4().hex[:6]

    db = get_service_client()
    audit = AuditService(db)
    auth = AuthService(db)

    print("=" * 68)
    print("CREATING A LIVE CONSENT REQUEST")
    print(f"  employee : {mask_email(employee_email)}")
    print(f"  email via: {settings.EMAIL_PROVIDER}")
    print("=" * 68)

    # Two verified companies to act as the parties.
    companies = {}
    for role, label in (("old", "Northwind Systems"), ("new", "Acme Analytics")):
        company, _key_row, plaintext = auth.register_company(
            CompanyRegistrationRequest(
                legal_name=f"{label} {run} Pvt Ltd",
                contact_email=f"hr+{role}{run}@staging.example",
            )
        )
        db.table("companies").update(
            {"status": "verified", "verified_at": datetime.now(timezone.utc).isoformat()}
        ).eq("id", company["id"]).execute()
        companies[role] = {"row": company, "key": plaintext}
        print(f"  [ok] {label} verified  id={company['id'][:8]}...")

    ctx_new = auth.authenticate(companies["new"]["key"])
    if ctx_new is None:
        print("  [fail] requesting company could not authenticate")
        return 1

    transfers = TransferService(db, audit, NullConnector())
    transfer = transfers.create_transfer(
        payload=TransferCreateRequest(
            from_company_id=uuid.UUID(companies["old"]["row"]["id"]),
            employee=EmployeeReferenceInput(
                full_name="Asha Menon", email=employee_email
            ),
            # Three types, so scope narrowing is visible in the portal.
            requested_documents=["experience_letter", "form_16", "salary_slip"],
            delivery_endpoint="https://example.com/docflow/ingest",
        ),
        requesting_company_id=uuid.UUID(companies["new"]["row"]["id"]),
        actor_id=ctx_new.api_key_id,
    )
    print(f"  [ok] transfer created  id={transfer['id'][:8]}...  status={transfer['status']}")

    consent = ConsentService(db, audit, get_notification_sender())
    _token_row, plaintext_token = consent.create_consent_request(
        transfer_id=uuid.UUID(transfer["id"]),
        requesting_company_id=uuid.UUID(companies["new"]["row"]["id"]),
        actor_id=ctx_new.api_key_id,
    )
    print("  [ok] consent request sent - ONE email delivered")
    print("       (the one-time password is sent when you click Continue)")

    portal = settings.CONSENT_PORTAL_URL.rstrip("/")
    print()
    print("=" * 68)
    print("OPEN THIS URL")
    print("=" * 68)
    print(f"{portal}/{plaintext_token}")
    print()
    print("The same link is in the email that just arrived.")
    print(f"Transfer reference: {transfer['id']}")
    print("Requested: experience letter, Form 16, salary slips")
    print("Try approving only SOME of them - the portal is built to narrow scope.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
