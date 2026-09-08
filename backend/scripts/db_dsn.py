"""Load and normalise the migration database DSN.

WHY THIS EXISTS
---------------
A PostgreSQL URI puts the password in the userinfo section, where '@', ':',
'/', '?', '#', '[', ']' and '%' are reserved characters. A password containing
any of them makes the URI ambiguous: the parser splits in the wrong place and
reports a nonsense hostname, which looks like a DNS failure rather than a
quoting problem.

Supabase generates passwords that can contain such characters, so this reads
DATABASE_URL and re-encodes the password before handing the DSN to psycopg.

NOTHING HERE PRINTS A SECRET. The password is decoded, re-encoded, and returned
inside the DSN; no code path logs or displays it.
"""

from __future__ import annotations

import pathlib
import re
from urllib.parse import quote, unquote

_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def load_env(path: str | pathlib.Path = ".env") -> dict[str, str]:
    """Read a .env file into a dict. No interpolation, no shell semantics."""
    env: dict[str, str] = {}
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _LINE.match(stripped)
        if match:
            env[match.group(1)] = match.group(2).strip()
    return env


def normalise_dsn(dsn: str) -> str:
    """Return the DSN with its password correctly percent-encoded.

    Splits the userinfo at the LAST '@' before the host, so a password
    containing '@' is handled correctly - which is exactly the case a naive
    split gets wrong.
    """
    if "://" not in dsn:
        raise ValueError("DATABASE_URL is not a URI")

    scheme, rest = dsn.split("://", 1)

    # Separate netloc from path/query.
    for separator in ("/", "?"):
        if separator in rest:
            netloc, tail = rest.split(separator, 1)
            tail = separator + tail
            break
    else:
        netloc, tail = rest, ""

    if "@" not in netloc:
        return dsn  # no credentials embedded; nothing to fix

    userinfo, hostport = netloc.rsplit("@", 1)

    if ":" in userinfo:
        user, password = userinfo.split(":", 1)
    else:
        user, password = userinfo, ""

    # Decode first so an already-encoded password is not double-encoded.
    password = unquote(password)

    encoded_user = quote(unquote(user), safe="")
    encoded_password = quote(password, safe="")

    credentials = f"{encoded_user}:{encoded_password}" if password else encoded_user
    return f"{scheme}://{credentials}@{hostport}{tail}"


def get_dsn(path: str | pathlib.Path = ".env") -> str:
    env = load_env(path)
    dsn = env.get("DATABASE_URL", "")
    if not dsn:
        raise ValueError("DATABASE_URL is not set in .env")
    return normalise_dsn(dsn)
