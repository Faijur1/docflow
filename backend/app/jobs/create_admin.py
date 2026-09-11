"""Create a platform administrator.

    python -m app.jobs.create_admin

WHY THIS IS A CLI AND NOT A ROUTE
---------------------------------
A platform admin can verify companies, which is what allows a company to
receive other people's employment documents. A self-service route for creating
one would mean the most privileged role in the system is reachable over the
internet - and the first-admin problem ("allow signup while no admins exist")
is a well-worn way to hand an attacker the platform.

Requiring shell access and database credentials means creating an admin already
implies control of the deployment. There is nothing to bypass.

The password is read with getpass, so it is never echoed, never in argv, and
never in shell history.
"""

from __future__ import annotations

import getpass
import logging
import pathlib
import re
import sys

BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

logger = logging.getLogger(__name__)

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$")
_MIN_PASSWORD = 12


def _prompt(label: str) -> str:
    try:
        return input(f"{label}: ").strip()
    except EOFError:
        return ""


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]

    # Imported here, not at module level: settings validate on import and raise
    # when a secret is missing. A top-level import would exit with a traceback
    # instead of a usable message.
    try:
        logging.basicConfig(level=logging.WARNING)
        from app.db.session import get_service_client
        from app.services.user_service import DuplicateUserError, UserService
    except Exception as exc:
        print(f"Could not start: {type(exc).__name__}")
        print("Check that backend/.env is present and complete.")
        return 2

    print("=" * 60)
    print("CREATE A PLATFORM ADMINISTRATOR")
    print("=" * 60)
    print("This account can verify companies, which lets them receive")
    print("employees' documents. Create it only for someone who should")
    print("hold that responsibility.")
    print()

    email = argv[0] if argv else _prompt("Email")
    if not _EMAIL.match(email.lower()):
        print("That does not look like an email address.")
        return 2

    # Validate with the SAME library the login endpoint uses. A looser check
    # here would happily create an administrator who can never sign in - the
    # API rejects reserved domains such as .test and .invalid.
    try:
        from email_validator import EmailNotValidError, validate_email

        email = validate_email(email, check_deliverability=False).normalized
    except ImportError:
        pass
    except EmailNotValidError as exc:
        print(f"That address cannot be used: {exc}")
        print("Reserved domains such as .test and .invalid are refused by the")
        print("sign-in endpoint, so an admin created with one could not log in.")
        return 2

    full_name = argv[1] if len(argv) > 1 else _prompt("Full name")
    if not full_name:
        print("A full name is required, so decisions can be attributed to a person.")
        return 2

    # getpass keeps the password out of the terminal, out of argv, and out of
    # shell history.
    password = getpass.getpass("Password (minimum 12 characters): ")
    if len(password) < _MIN_PASSWORD:
        print(f"Password must be at least {_MIN_PASSWORD} characters.")
        return 2

    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("Those passwords do not match.")
        return 2

    try:
        db = get_service_client()
        service = UserService(db)

        existing = (
            db.table("platform_admins").select("id", count="exact").execute()
        )
        count = getattr(existing, "count", None)
        if count == 0:
            print()
            print("This is the FIRST administrator for this deployment.")

        admin = service.create_platform_admin(
            email=email, full_name=full_name, password=password
        )
    except DuplicateUserError:
        print("An administrator already exists with that email address.")
        return 1
    except Exception as exc:
        print(f"Could not create the administrator: {type(exc).__name__}")
        logger.debug("Admin creation failed", exc_info=True)
        return 1
    finally:
        # Drop the password from this frame as soon as it is no longer needed.
        password = confirm = ""

    print()
    print("Administrator created.")
    print(f"  id    : {admin['id']}")
    print(f"  email : {admin['email']}")
    print()
    print("Sign in at POST /api/v1/admin/login")
    print("Note: an administrator who has made verification decisions cannot be")
    print("deleted, so that past decisions remain attributable.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
