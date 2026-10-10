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

# -----------------------------------------------------------------------------
# Which evidence a registration should be asked for
# -----------------------------------------------------------------------------
#
# WHAT THIS LIST IS AND IS NOT
#
# It decides which QUESTION to ask a registrant: can you receive mail at your
# own company's domain, or can you show us a GST/CIN registration? It is a
# routing hint, and it is not a security control. Two reasons it cannot be one:
#
#   * It is never complete. A company on a niche provider looks corporate, and
#     a one-person company on a vanity domain looks corporate and is.
#   * Being on a corporate domain proves nothing about a company existing. It
#     shows somebody controls a mailbox.
#
# The control is the human review that happens on both paths. Describing this
# list as fraud prevention would be claiming a property it does not have.
#
# Indian context matters here: plenty of legitimate small employers run on
# Gmail, which is exactly why the documents path exists rather than registration
# simply refusing them.
_FREE_PROVIDERS = frozenset(
    {
        # Global
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.co.in",
        "yahoo.co.uk",
        "ymail.com",
        "rocketmail.com",
        "outlook.com",
        "hotmail.com",
        "hotmail.co.uk",
        "live.com",
        "msn.com",
        "aol.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "proton.me",
        "protonmail.com",
        "pm.me",
        "zoho.com",
        "zohomail.in",
        "gmx.com",
        "gmx.de",
        "mail.com",
        "yandex.com",
        "yandex.ru",
        # Indian consumer and ISP mail
        "rediffmail.com",
        "rediff.com",
        "indiatimes.com",
        "sify.com",
        "bsnl.in",
        "airtelmail.in",
        "vsnl.net",
        "vsnl.com",
        # Disposable, which is a different problem wearing the same shape: a
        # registrant who cannot be reached again is not verifiable by mail
        # either, so they belong on the documents path.
        "mailinator.com",
        "guerrillamail.com",
        "10minutemail.com",
        "tempmail.com",
        "throwawaymail.com",
        "yopmail.com",
        "sharklasers.com",
        "trashmail.com",
    }
)


def is_free_provider(domain: str | None) -> bool:
    """True when a domain is a mailbox provider rather than an employer.

    An unusable or missing domain counts as free, so the registration lands on
    the documents path. The alternative - treating "I could not read it" as
    "this is a corporate domain" - would route an unverifiable registrant to
    the path that asks for less.
    """
    if not domain:
        return True
    return domain.lower().lstrip(".") in _FREE_PROVIDERS


def verification_path_for(email: str) -> str:
    """'domain' when the registrant can be mailed at their employer's domain.

    'documents' otherwise, meaning GST or CIN is required and a human decides.
    """
    return "documents" if is_free_provider(domain_of(email)) else "domain"
