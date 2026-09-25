"""What an email address says about the organisation behind it.

WHY DERIVE RATHER THAN ASK
--------------------------
Registration used to take the company's domain as its own field, validated for
shape and believed. Nothing connected it to the person signing up, so a
registration from a free-provider address could assert any corporate domain and
be stored as `verified_domain` - well-formed, and untrue.

Deriving it from the registrant's own address removes the gap by construction:
there is no second value that can disagree with the first. What is derived is a
CLAIM - it says where they could receive mail at sign-up, nothing more - and it
is stored as `claimed_domain` for exactly that reason.
"""

from __future__ import annotations

import re

# A domain as it may be stored: lower case, no leading "www.", at least one dot.
_DOMAIN_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"
)


def domain_of(email: str) -> str | None:
    """The domain part of an address, normalised, or None if it is unusable.

    Returns None rather than raising: a malformed address has already been
    refused by the schema's EmailStr, so reaching here with one means something
    unusual, and a registration should not fail on a value that is only ever
    advisory.
    """
    if not email or "@" not in email:
        return None

    domain = email.rsplit("@", 1)[1].strip().lower().rstrip(".")
    domain = domain.removeprefix("www.")

    return domain if _DOMAIN_RE.match(domain) else None
