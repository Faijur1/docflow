"""Complete a paused consent flow using the OTP from the employee's inbox.

    python scripts/resume_consent.py <otp>

WHY A HANDOFF FILE IS NEEDED
----------------------------
Only the SHA-256 of a consent token is stored, so the plaintext cannot be
recovered from the database - that is the design working correctly. But this
script runs in a separate process from runtime_test.py, after a human has read
their inbox, so the token has to survive the gap somehow.

runtime_test.py therefore writes the token to a scratch file OUTSIDE the
repository, and this script consumes and deletes it. That file is a live bearer
capability for the duration: it is written with owner-only permissions, deleted
on use, and this whole mechanism exists only to make a staging test possible. No
production code path writes a consent token to disk.

The OTP is read from argv, used once, and never logged or stored.
"""

from __future__ import annotations

import json
import logging
import pathlib
import sys
import uuid

BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))
sys.path.insert(0, str(BACKEND_ROOT / "scripts"))

logging.basicConfig(level=logging.WARNING)

from handoff import HANDOFF_PATH, clear_handoff, read_handoff  # noqa: E402

from app.db.session import get_service_client                    # noqa: E402
from app.services.audit_service import AuditService              # noqa: E402
from app.services.connectors import NullConnector                # noqa: E402
from app.services.consent_service import ConsentService          # noqa: E402
from app.services.notifications import get_notification_sender   # noqa: E402
from app.services.transfer_service import TransferService        # noqa: E402


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python scripts/resume_consent.py <otp>")
        return 2

    otp = argv[0].strip()

    handoff = read_handoff()
    if handoff is None:
        print(f"No paused run found at {HANDOFF_PATH}.")
        print("Run scripts/runtime_test.py <employee-email> first.")
        return 2

    transfer_id = handoff["transfer_id"]
    token = handoff["consent_token"]
    actor_old = uuid.UUID(handoff["actor_old"])

    db = get_service_client()
    audit = AuditService(db)
    consent = ConsentService(db, audit, get_notification_sender())
    transfers = TransferService(db, audit, NullConnector())

    print("=" * 66)
    print("RESUME CONSENT")
    print("=" * 66)
    print(f"  transfer : {transfer_id[:8]}...")

    # Go through the real service path, so this proves the OTP that was
    # delivered is the OTP the production code accepts.
    try:
        result = consent.record_decision(
            presented_token=token,
            otp=otp,
            decision="grant",
            scope_documents=["experience_letter"],   # narrower than requested
            ip_address=None,
            user_agent="resume-consent-script",
        )
    except Exception as exc:
        print(f"\n  [FAIL] {type(exc).__name__}: {exc}")
        print("  The token is still live; check the code and try again.")
        return 1

    consent_row = result.consent
    print(f"  [PASS] consent recorded  id={consent_row['id'][:8]}...")
    print(f"         scope           = {consent_row['scope_documents']}")
    print(f"         notice version  = {consent_row['consent_text_version']}")
    print(f"         record_hash     = {consent_row['record_hash'][:16]}...")

    status = db.table("transfers").select("status").eq(
        "id", transfer_id).execute().data[0]["status"]
    print(f"  [{'PASS' if status == 'consented' else 'FAIL'}] transfer status = {status}")

    # Carry on to execution, which is what consent actually authorises.
    started = transfers.start_transfer(
        transfer_id=uuid.UUID(transfer_id),
        company_id=uuid.UUID(handoff["from_company_id"]),
        actor_id=actor_old,
    )
    print(f"  [PASS] transfer started  authorised={started['authorised_documents']}")

    # The token is spent; the handoff file must not outlive it.
    clear_handoff()
    print(f"\n  handoff file deleted: {HANDOFF_PATH}")

    _report_trail(db)
    return 0


def _report_trail(db) -> None:
    rows = (
        db.table("audit_log")
        .select("seq,action,actor_type,actor_id")
        .order("seq", desc=False)
        .execute()
    ).data
    print("\n" + "=" * 66)
    print("AUDIT TRAIL")
    print("=" * 66)
    for row in rows:
        identified = "yes" if row.get("actor_id") else "NO"
        print(f"  {row['seq']:<4}{row['action']:<24}{row['actor_type']:<15}"
              f"actor={identified}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
