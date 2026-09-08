"""Delivery grants: the capability that lets documents move without us.

WHAT A GRANT IS
---------------
A short-lived, signed statement that says: "the holder of this may deliver
exactly these document types, for this transfer, from this company to this
company, until this moment." We hand it to the former employer's connector and
step out of the way. Their HR system connects directly to the new employer and
presents it; the new employer verifies the signature and accepts the documents.

The platform is never in the data path. It cannot see, cache, or intercept the
documents, because there is no endpoint of ours that they pass through.

WHY A SIGNED TOKEN RATHER THAN A DATABASE LOOKUP
The receiving company must be able to verify a grant without calling us, so a
delivery cannot be blocked by our availability. The signature carries its own
proof. We still record issuance for audit, and the nonce lets the receiver
detect replay.

WHY HMAC RATHER THAN A PUBLIC-KEY SIGNATURE
Both verifying parties are already authenticated to us and can hold a shared
verification secret. HMAC-SHA256 is simpler to operate and has no key-format
footguns. If third parties ever need to verify grants without a shared secret,
this becomes Ed25519 - the payload format below would not need to change.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.core.config import settings

# Bumped if the payload format ever changes, so old grants cannot be
# reinterpreted under new rules.
_GRANT_VERSION = 1


class InvalidGrantError(ValueError):
    """Raised when a grant is malformed, mis-signed, or expired."""


@dataclass(frozen=True, slots=True)
class DeliveryGrant:
    transfer_id: UUID
    from_company_id: UUID
    to_company_id: UUID
    document_types: tuple[str, ...]
    issued_at: datetime
    expires_at: datetime
    nonce: str


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(payload: bytes) -> str:
    return _b64url_encode(
        hmac.new(
            settings.SECRET_KEY.encode("utf-8"), payload, hashlib.sha256
        ).digest()
    )


def issue_grant(
    *,
    transfer_id: UUID,
    from_company_id: UUID,
    to_company_id: UUID,
    document_types: list[str],
    ttl_minutes: int | None = None,
) -> tuple[str, DeliveryGrant]:
    """Mint a delivery grant. Returns (token, grant).

    document_types must already be narrowed to the consented scope by the
    caller - this function signs what it is given and does not consult consent
    itself. See TransferService.start_transfer for that check.
    """
    now = datetime.now(timezone.utc)
    ttl = ttl_minutes or settings.DELIVERY_GRANT_TTL_MINUTES
    expires_at = now + timedelta(minutes=ttl)

    grant = DeliveryGrant(
        transfer_id=transfer_id,
        from_company_id=from_company_id,
        to_company_id=to_company_id,
        document_types=tuple(sorted(document_types)),
        issued_at=now,
        expires_at=expires_at,
        # Lets the receiving company detect a replayed grant.
        nonce=secrets.token_urlsafe(16),
    )

    payload = {
        "v": _GRANT_VERSION,
        "tid": str(grant.transfer_id),
        "from": str(grant.from_company_id),
        "to": str(grant.to_company_id),
        "docs": list(grant.document_types),
        "iat": int(grant.issued_at.timestamp()),
        "exp": int(grant.expires_at.timestamp()),
        "nonce": grant.nonce,
    }
    # sort_keys and compact separators make the encoding canonical, so the
    # bytes that were signed are exactly the bytes that get verified.
    encoded = _b64url_encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    return f"{encoded}.{_sign(encoded.encode('ascii'))}", grant


def verify_grant(token: str) -> DeliveryGrant:
    """Verify and decode a delivery grant, or raise InvalidGrantError."""
    if not token or len(token) > 4096:
        raise InvalidGrantError("Malformed grant.")

    try:
        encoded, signature = token.split(".", 1)
    except ValueError:
        raise InvalidGrantError("Malformed grant.") from None

    # Constant-time comparison: a byte-by-byte check would leak how much of a
    # forged signature was correct, allowing it to be built up incrementally.
    if not hmac.compare_digest(_sign(encoded.encode("ascii")), signature):
        raise InvalidGrantError("Grant signature is not valid.")

    try:
        payload = json.loads(_b64url_decode(encoded))
    except (ValueError, TypeError):
        raise InvalidGrantError("Malformed grant.") from None

    if payload.get("v") != _GRANT_VERSION:
        raise InvalidGrantError("Unsupported grant version.")

    try:
        expires_at = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
        issued_at = datetime.fromtimestamp(payload["iat"], tz=timezone.utc)
        grant = DeliveryGrant(
            transfer_id=UUID(payload["tid"]),
            from_company_id=UUID(payload["from"]),
            to_company_id=UUID(payload["to"]),
            document_types=tuple(payload["docs"]),
            issued_at=issued_at,
            expires_at=expires_at,
            nonce=payload["nonce"],
        )
    except (KeyError, ValueError, TypeError):
        raise InvalidGrantError("Malformed grant.") from None

    # Expiry is checked after signature verification: an attacker must not be
    # able to learn anything from a forged token that happens to be in date.
    if expires_at <= datetime.now(timezone.utc):
        raise InvalidGrantError("Grant has expired.")

    return grant
