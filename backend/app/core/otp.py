"""One-time password and consent token primitives.

NOTHING IN THIS MODULE MAY BE LOGGED. Not the OTP, not the token, not the
hashes. The functions here return secrets to their caller and the caller is
responsible for putting them in exactly one place: an outbound message to the
employee.

Two different hashing strategies are used, for two different threat models:

  * Consent tokens carry 256 bits of entropy. SHA-256 is correct - the input
    cannot be brute-forced, so a slow KDF would add latency and nothing else.

  * OTPs have only 10^6 possibilities. Neither a plain nor a slow hash protects
    them from an attacker holding a database dump (Argon2 at 40ms/guess still
    exhausts the space in about eleven hours). An HMAC keyed with a pepper that
    lives outside the database defeats that attack entirely: without the key,
    the digest cannot be attacked at all.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from app.core.config import settings

# 32 bytes -> 43 URL-safe characters, embedded in the employee's consent link.
_TOKEN_BYTES = 32


def generate_consent_token() -> tuple[str, str]:
    """Mint a consent token. Returns (plaintext, sha256_hex).

    The plaintext goes into the employee's link and is never persisted.
    """
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    return token, hash_consent_token(token)


def hash_consent_token(token: str) -> str:
    """SHA-256 hex of a consent token, for lookup and comparison."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_consent_token(presented: str, stored_hash: str) -> bool:
    """Constant-time comparison of a presented token against a stored hash."""
    return hmac.compare_digest(hash_consent_token(presented), stored_hash)


def generate_otp() -> str:
    """Generate a numeric OTP using the CSPRNG.

    secrets.randbelow, not random.randint: the latter is a Mersenne Twister and
    its output is predictable from previous values.
    """
    upper = 10**settings.OTP_LENGTH
    return str(secrets.randbelow(upper)).zfill(settings.OTP_LENGTH)


def hash_otp(otp: str, token_id: str) -> str:
    """Keyed HMAC-SHA256 of an OTP, bound to the token it belongs to.

    Including token_id in the message means an OTP captured for one consent
    request cannot be replayed against another, even in the vanishingly rare
    case that the same digits are issued twice.
    """
    message = f"{token_id}:{otp}".encode("utf-8")
    return hmac.new(
        settings.OTP_PEPPER.encode("utf-8"), message, hashlib.sha256
    ).hexdigest()


def verify_otp(presented: str, token_id: str, stored_hash: str) -> bool:
    """Constant-time OTP verification.

    compare_digest rather than ==, so the number of matching leading digits
    cannot be inferred from how long the comparison took.
    """
    if not presented or not stored_hash:
        return False
    return hmac.compare_digest(hash_otp(presented, token_id), stored_hash)


def mask_email(email: str) -> str:
    """Mask an address for display: 'asha@mail.example' -> 'a***@m***.example'.

    Shown so the employee can confirm which mailbox to check, without the
    response disclosing a full address to whoever holds the link.
    """
    try:
        local, domain = email.split("@", 1)
    except ValueError:
        return "***"

    masked_local = f"{local[0]}***" if local else "***"

    parts = domain.split(".")
    if len(parts) >= 2:
        masked_domain = f"{parts[0][0]}***." + ".".join(parts[1:])
    else:
        masked_domain = "***"

    return f"{masked_local}@{masked_domain}"


def mask_phone(phone: str) -> str:
    """Mask a phone number, revealing only the final two digits."""
    if len(phone) < 4:
        return "***"
    return f"***{phone[-2:]}"
