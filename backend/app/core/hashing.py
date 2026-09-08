"""Cryptographic helpers: API key generation, hashing, and blind indexes.

Nothing in this module ever logs or returns a secret it was given. The one
function that produces a plaintext secret (`generate_api_key`) hands it to the
caller exactly once and keeps no copy.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import settings

# Length of the random component of a key prefix, matching the database
# constraint company_api_keys_prefix_format.
_PREFIX_RANDOM_LEN = 8
# 32 bytes of entropy, URL-safe base64 encoded (43 characters).
_SECRET_BYTES = 32

# A presented key looks like: dfk_live_a1b2c3d4_<secret>
_API_KEY_PATTERN = re.compile(
    r"^(?P<prefix>dfk_(?:live|test)_[A-Za-z0-9]{8})_(?P<secret>[A-Za-z0-9_-]{43})$"
)

_hasher = PasswordHasher(
    time_cost=settings.ARGON2_TIME_COST,
    memory_cost=settings.ARGON2_MEMORY_COST_KIB,
    parallelism=settings.ARGON2_PARALLELISM,
)

# Precomputed hash of a value no caller can present. When a key prefix is not
# found we verify against this instead of returning early, so a missing key and
# a wrong secret take indistinguishable time. Without it, response latency
# leaks which prefixes exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(_SECRET_BYTES))


@dataclass(frozen=True, slots=True)
class GeneratedApiKey:
    """A freshly minted key.

    `plaintext` is shown to the customer once and then discarded; only
    `prefix` and `hash` are ever persisted.
    """

    prefix: str
    plaintext: str
    hash: str


def generate_api_key() -> GeneratedApiKey:
    """Mint a new API key. The plaintext is unrecoverable after this returns."""
    # token_urlsafe can emit '-' and '_'; restrict the prefix to alphanumerics
    # so it satisfies the database's prefix format constraint.
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    random_part = "".join(secrets.choice(alphabet) for _ in range(_PREFIX_RANDOM_LEN))
    prefix = f"dfk_{settings.API_KEY_ENVIRONMENT}_{random_part}"

    secret = secrets.token_urlsafe(_SECRET_BYTES)
    plaintext = f"{prefix}_{secret}"

    return GeneratedApiKey(prefix=prefix, plaintext=plaintext, hash=_hasher.hash(secret))


def parse_api_key(presented: str) -> tuple[str, str] | None:
    """Split a presented key into (prefix, secret), or None if malformed.

    Returning None rather than raising keeps malformed input on the same code
    path as a wrong secret, so callers cannot accidentally respond differently.
    """
    match = _API_KEY_PATTERN.match(presented)
    if match is None:
        return None
    return match.group("prefix"), match.group("secret")


def verify_api_key_secret(secret: str, stored_hash: str) -> bool:
    """Verify a secret against a stored Argon2 hash. Never raises on mismatch."""
    try:
        return _hasher.verify(stored_hash, secret)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def perform_dummy_verification() -> None:
    """Burn the same work as a real verification, for timing equalisation.

    Call this when the key prefix was not found, before returning 401.
    """
    try:
        _hasher.verify(_DUMMY_HASH, "invalid")
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        pass


def needs_rehash(stored_hash: str) -> bool:
    """True when a stored hash predates the current Argon2 parameters."""
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return False


def hash_secret(secret: str) -> str:
    """Argon2id hash of an arbitrary secret (used for user passwords later)."""
    return _hasher.hash(secret)


# -----------------------------------------------------------------------------
# Blind indexes
# -----------------------------------------------------------------------------
# A blind index lets us look up an employee by email without querying on the
# plaintext address. HMAC (not a bare hash) because the input space of email
# addresses is small enough to brute-force: the server-side pepper is what makes
# the digest unguessable to anyone who only has the database.


def normalize_email(email: str) -> str:
    """Canonical form for storage and hashing: NFKC, trimmed, lowercased."""
    return unicodedata.normalize("NFKC", email).strip().lower()


def normalize_phone(phone: str) -> str:
    """Canonical E.164-ish form: strip everything except digits and a leading +."""
    cleaned = re.sub(r"[^\d+]", "", phone.strip())
    return cleaned


def blind_index(value: str) -> str:
    """Keyed HMAC-SHA256 digest, hex encoded to match the schema constraint."""
    return hmac.new(
        settings.BLIND_INDEX_PEPPER.encode("utf-8"),
        value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def email_blind_index(email: str) -> str:
    return blind_index(normalize_email(email))


def phone_blind_index(phone: str) -> str:
    return blind_index(normalize_phone(phone))
