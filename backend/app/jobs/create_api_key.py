"""Mint an API key for a company, from the command line.

WHY THIS EXISTS
---------------
Keys can be created through POST /api/v1/auth/keys, but that endpoint needs a
credential to call it - and the portal has no key-management screen yet. So the
first key for a company has nowhere to come from, which is a problem for
integration testing and for onboarding a real customer's HR system.

Deliberately not a database insert. A key is stored as an Argon2id digest with a
non-secret prefix, and hand-writing that row is how a key ends up stored in a
form that cannot authenticate, or worse, stored in plaintext. This goes through
the same service the endpoint uses.

USAGE
    python -m app.jobs.create_api_key "Company Legal Name" [--days N]
    python -m app.jobs.create_api_key --id <uuid> [--days N]
    python -m app.jobs.create_api_key --id <uuid> --scope locations:manage

The plaintext key is printed once and never persisted. If it is lost, revoke it
and mint another; there is no recovery, by design.
"""

from __future__ import annotations

import argparse
import sys

from app.db.session import get_service_client
from app.schemas.auth import ApiKeyCreateRequest
from app.services.auth_service import AuthService


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Mint an API key for a company (development and onboarding)."
    )
    parser.add_argument(
        "company",
        nargs="?",
        help="The company's exact legal_name. Omit when using --id.",
    )
    parser.add_argument(
        "--id",
        dest="company_id",
        help="The company's id. Use this when two companies share a legal name, "
        "which the schema permits and which is exactly the case where issuing a "
        "credential to the wrong one would be least noticeable.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Lifetime in days. Short by default: a test key that never expires "
        "is a permanent credential someone forgets about (default: 7)",
    )
    parser.add_argument(
        "--name",
        default="cli-issued key",
        help="Label recorded against the key, for the audit trail",
    )
    parser.add_argument(
        "--scope",
        action="append",
        dest="scopes",
        help="Grant one scope, repeatable. Omit for the default set. Some "
        "scopes are deliberately outside the default - locations:manage "
        "reshapes the organisation, so a key does not get it by accident.",
    )
    args = parser.parse_args()

    if not args.company and not args.company_id:
        parser.error("give a legal name or --id")

    db = get_service_client()
    query = db.table("companies").select("id,legal_name,status")
    query = (
        query.eq("id", args.company_id)
        if args.company_id
        else query.eq("legal_name", args.company)
    )
    rows = query.execute().data

    if not rows:
        print(f"No company matching {args.company_id or args.company!r}.")
        print("Names must match exactly. Registered companies:")
        for c in (
            db.table("companies").select("legal_name,status").execute()
        ).data:
            print(f"  {c['legal_name']}  ({c['status']})")
        return 1

    if len(rows) > 1:
        # Legal names are not unique in this schema, and two companies sharing
        # one is exactly the situation where issuing a credential to the wrong
        # one would be least noticeable.
        print(f"{len(rows)} companies share that name. Re-run with one of:")
        for c in rows:
            print(f"  --id {c['id']}   ({c['status']})")
        return 1

    company = rows[0]

    if company["status"] != "verified":
        # API-key authentication refuses an unverified company, so the key would
        # exist and never work. Saying so now beats debugging a 401 later.
        print(
            f"{company['legal_name']} is {company['status']}, not verified. "
            "Authentication refuses keys belonging to an unverified company, so "
            "this key could not be used. Approve the company first."
        )
        return 1

    service = AuthService(db)
    row, plaintext = service.issue_api_key(
        company["id"],
        ApiKeyCreateRequest(
            name=args.name,
            expires_in_days=args.days,
            # Omitted entirely when unset, so the schema's default set applies
            # rather than an empty list being taken as "no permissions".
            **({"scopes": args.scopes} if args.scopes else {}),
        ),
    )

    print("=" * 68)
    print(f"API key for {company['legal_name']}")
    print("=" * 68)
    print(f"  key id   : {row['id']}")
    print(f"  prefix   : {row['key_prefix']}")
    print(f"  scopes   : {', '.join(row['scopes'])}")
    print(f"  expires  : {row.get('expires_at') or 'never'}")
    print()
    print("  Send it as:  Authorization: Bearer <key>")
    print()
    print(f"  {plaintext}")
    print()
    print("Shown once. It is not stored and cannot be recovered - only revoked")
    print("and replaced. It can act for this company on real employee data, so")
    print("keep it out of commits, tickets and screenshots.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
