"""Set a new password for one company user, from the terminal.

    python scripts/reset_user_password.py
    python scripts/reset_user_password.py someone@example.com

WHY THIS EXISTS
---------------
The self-service route is an emailed link. On a deployment whose sender can
only reach one inbox - or any time an address cannot receive mail - that route
is unavailable, and the alternative people reach for is editing password_hash
by hand. A hand-written hash is how an account ends up with a password nobody
can verify, or with its lockout counters and session cutoff left stale.

WHY IT GOES THROUGH THE REAL RESET PATH
---------------------------------------
It mints a reset token and spends it immediately, which is exactly what the
emailed link does when clicked. That means the password is checked against the
same policy, hashed by the same helper, the lockout is cleared, every session
issued earlier stops working, and the audit chain records a genuine password
reset rather than an unexplained change. Nothing here reimplements any of it.

THE PASSWORD
------------
Read with getpass, twice. It is never echoed, never in argv, never in shell
history, never logged, and never printed. Neither is the hash.

WHICH ACCOUNT
-------------
Exactly one, named by email, and the account is described back to you for
confirmation before anything changes. A platform administrator is refused -
that is a different account type with different consequences, and
app/jobs/create_admin.py is where those are made.
"""

from __future__ import annotations

import getpass
import logging
import pathlib
import sys

BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

logger = logging.getLogger(__name__)


def _prompt(label: str) -> str:
    try:
        return input(f"{label}: ").strip()
    except EOFError:
        return ""


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]

    # Imported here rather than at module level: settings validate on import
    # and raise when something is missing, and a traceback is a worse first
    # message than a sentence naming the file to check.
    try:
        logging.basicConfig(level=logging.WARNING)
        from app.core import password_policy
        from app.core.hashing import normalize_email
        from app.db.session import get_service_client
        from app.services.audit_service import AuditService
        from app.services.password_reset_service import PasswordResetService
        from app.services.user_service import (
            InvalidCredentialsError,
            UserService,
        )
    except Exception as exc:
        print(f"Could not start: {type(exc).__name__}")
        print("Check that backend/.env is present and complete.")
        return 2

    print("=" * 62)
    print("SET A NEW PASSWORD FOR ONE COMPANY USER")
    print("=" * 62)
    print("Every session that account has open will stop working.")
    print()

    email = argv[0] if argv else _prompt("Email")
    if "@" not in email:
        print("That does not look like an email address.")
        return 2
    email = normalize_email(email)

    try:
        db = get_service_client()
    except Exception as exc:
        print(f"Could not reach the database: {type(exc).__name__}")
        return 2

    # Described back before anything changes, so a typo cannot quietly reset
    # somebody else's account.
    rows = (
        db.table("company_users")
        .select("id,email,full_name,role,company_id,disabled_at")
        .eq("email", email)
        .limit(1)
        .execute()
    ).data
    if not rows:
        admins = (
            db.table("platform_admins")
            .select("id")
            .eq("email", email)
            .limit(1)
            .execute()
        ).data
        if admins:
            print("That address belongs to a platform administrator, not a")
            print("company user. This tool will not change it.")
            return 2
        print("No company user has that address.")
        return 1

    user = rows[0]
    company = (
        db.table("companies")
        .select("legal_name,status")
        .eq("id", user["company_id"])
        .limit(1)
        .execute()
    ).data
    company_name = company[0]["legal_name"] if company else "(unknown company)"

    print("About to change the password for:")
    print(f"  name    : {user['full_name']}")
    print(f"  email   : {user['email']}")
    print(f"  role    : {user['role']}")
    print(f"  company : {company_name}")
    if user.get("disabled_at"):
        print("  NOTE    : this account is disabled and cannot sign in even")
        print("            with a new password.")
    print()

    if _prompt("Type yes to continue").lower() != "yes":
        print("Nothing was changed.")
        return 1

    print()
    password = getpass.getpass("New password (minimum 12 characters): ")
    missing = password_policy.unmet(password)
    if missing:
        # The requirements, never the password.
        print("That password does not meet the policy. Missing:")
        for requirement in missing:
            print(f"  - {requirement}")
        return 2

    confirm = getpass.getpass("Type it again: ")
    if password != confirm:
        print("Those did not match. Nothing was changed.")
        return 2

    try:
        service = PasswordResetService(db, AuditService(db))

        # The same two steps the emailed link performs. request_reset only
        # creates the token - the router is what sends mail - so nothing is
        # emailed here, and the token is spent immediately below.
        pending = service.request_reset(email=email)
        if pending is None:
            print("That account could not be found on the second lookup.")
            return 1
        if pending.kind != "company_user":
            print("That address does not resolve to a company user.")
            return 2

        token = pending.reset_url.rstrip("/").rsplit("/", 1)[-1]
        service.complete_reset(presented=token, new_password=password)

        # Proven, not assumed: signing in is the thing the operator actually
        # needs to work, and a reset that wrote a hash nothing can verify
        # would otherwise be discovered at the login screen.
        UserService(db).authenticate_company_user(email=email, password=password)
    except InvalidCredentialsError:
        print("The password was set but sign-in did not accept it.")
        print("Nothing further was changed; please report this.")
        return 1
    except Exception as exc:
        print(f"Could not set the password: {type(exc).__name__}")
        logger.debug("Password reset failed", exc_info=True)
        return 1
    finally:
        # Out of this frame as soon as it is no longer needed.
        password = confirm = ""

    print()
    print("Password set, and sign-in verified with it.")
    print(f"  account          : {user['email']}")
    print("  earlier sessions : no longer valid")
    print("  lockout          : cleared")
    print()
    print("Recorded in the audit chain as a completed password reset.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
