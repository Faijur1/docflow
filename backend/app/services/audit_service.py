"""Append-only audit logging.

Writes into the hash-chained audit_log table. The chain is sealed by a database
trigger, so this service never computes a hash itself - it only supplies the
content.

WHAT MUST NEVER BE PASSED TO THIS SERVICE: OTPs, consent tokens, API keys,
document contents or URLs, or full contact details. Reference people and
resources by id. The metadata argument is scrubbed defensively below, but the
scrub is a safety net, not permission to be careless.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from supabase import Client

logger = logging.getLogger(__name__)

# Keys that must never reach the audit log, matched case-insensitively as
# substrings so 'otp_hash', 'api_key', and 'consent_token' are all caught.
_FORBIDDEN_KEY_FRAGMENTS = (
    "otp",
    "token",
    "secret",
    "password",
    "hash",
    "key",
    "authorization",
    "credential",
)


def _scrub(metadata: dict[str, Any]) -> dict[str, Any]:
    """Drop any key that looks like it carries a secret."""
    cleaned: dict[str, Any] = {}
    for key, value in metadata.items():
        lowered = key.lower()
        if any(fragment in lowered for fragment in _FORBIDDEN_KEY_FRAGMENTS):
            cleaned[key] = "[redacted]"
        elif isinstance(value, dict):
            cleaned[key] = _scrub(value)
        else:
            cleaned[key] = value
    return cleaned


class AuditService:
    def __init__(self, db: Client) -> None:
        self._db = db

    def record(
        self,
        *,
        actor_type: str,
        action: str,
        entity_type: str,
        actor_id: UUID | str | None = None,
        company_id: UUID | str | None = None,
        entity_id: UUID | str | None = None,
        transfer_id: UUID | str | None = None,
        outcome: str = "success",
        ip_address: str | None = None,
        user_agent: str | None = None,
        request_id: UUID | str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Append one audit entry.

        Failures are logged but never raised. An audit write must not be able to
        fail the operation it is describing - that would let an attacker who can
        break logging also block legitimate work. The failure itself is loud in
        the application log so it is not silent.
        """
        # The database enforces this too (audit_log_actor_identified), but a
        # constraint violation surfaces as an opaque 23514 from PostgREST that
        # the except block below swallows. Naming the programming error here
        # means a missing actor is diagnosable from the log alone.
        if actor_type != "system" and actor_id is None:
            logger.error(
                "AUDIT ACTOR MISSING for action=%s: actor_type=%s requires an "
                "actor_id. This entry will be REJECTED by the database and the "
                "action will go unrecorded.",
                action,
                actor_type,
            )

        row = {
            "actor_type": actor_type,
            "actor_id": str(actor_id) if actor_id else None,
            "company_id": str(company_id) if company_id else None,
            "action": action,
            "entity_type": entity_type,
            "entity_id": str(entity_id) if entity_id else None,
            "transfer_id": str(transfer_id) if transfer_id else None,
            "outcome": outcome,
            "ip_address": ip_address,
            "user_agent": user_agent[:512] if user_agent else None,
            "request_id": str(request_id) if request_id else None,
            "metadata": _scrub(metadata or {}),
        }

        try:
            self._db.table("audit_log").insert(row).execute()
        except Exception:
            logger.error(
                "AUDIT WRITE FAILED for action=%s entity=%s - the operation "
                "proceeded but is not recorded",
                action,
                entity_type,
                exc_info=True,
            )
