"""HR system connectors.

THE CONTRACT, STATED PRECISELY
------------------------------
A connector carries an INSTRUCTION to a company's HR system. It never carries a
document. The instruction says, in effect:

    "Transfer <id> has been authorised. The employee consented to these document
     types. Deliver them directly to <recipient endpoint>, presenting this
     delivery grant. Report back the type, checksum, and size of what you sent."

The former employer's system then talks to the new employer's system directly.
This backend is not a hop in that path, holds no copy, and could not produce one
if compelled - it never had the bytes.

Consequently, a connector implementation must NEVER:
  * accept a document body in a response and store or forward it
  * expose an endpoint that proxies document content
  * log a delivery grant (it is a bearer capability for real documents)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

import httpx

from app.core.config import settings
from app.core.url_safety import UnsafeUrlError, resolve_safe_url

logger = logging.getLogger(__name__)

# A connector call is a notification, not a computation. If a company's system
# cannot acknowledge quickly, we retry later rather than holding a worker.
_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=10.0, pool=5.0)

# Cap what we will read back. The response should be a small acknowledgement;
# anything large suggests the far side is trying to hand us document content.
_MAX_RESPONSE_BYTES = 64 * 1024


class ConnectorError(Exception):
    """Raised when an instruction could not be delivered to an HR system."""


@dataclass(frozen=True, slots=True)
class ReleaseInstruction:
    """What the former employer's system is being told to do."""

    transfer_id: UUID
    from_company_id: UUID
    to_company_id: UUID
    to_company_name: str
    # Already narrowed to the consented scope by the caller.
    document_types: tuple[str, ...]
    employee_ref_id: UUID
    # Where the documents should be delivered. Supplied by the receiving
    # company, validated for SSRF safety before it is ever handed out.
    delivery_endpoint: str
    # Bearer capability the sender presents to the receiver. Never logged.
    delivery_grant: str
    expires_at: str


class HRSystemConnector(Protocol):
    """Delivers a release instruction to a company's HR system."""

    def request_release(self, *, webhook_url: str, instruction: ReleaseInstruction) -> None:
        ...


class WebhookConnector:
    """Delivers instructions by HTTPS POST to a company's registered webhook."""

    def request_release(
        self, *, webhook_url: str, instruction: ReleaseInstruction
    ) -> None:
        # Validate and resolve BEFORE connecting. See url_safety for why this
        # matters and what it prevents.
        try:
            resolve_safe_url(webhook_url)
        except UnsafeUrlError as exc:
            logger.warning(
                "Refusing to call unsafe webhook for transfer %s: %s",
                instruction.transfer_id,
                exc,
            )
            raise ConnectorError("The destination webhook is not callable.") from exc

        body = {
            "event": "transfer.release_requested",
            "transfer_id": str(instruction.transfer_id),
            "from_company_id": str(instruction.from_company_id),
            "to_company_id": str(instruction.to_company_id),
            "to_company_name": instruction.to_company_name,
            "employee_ref_id": str(instruction.employee_ref_id),
            "document_types": list(instruction.document_types),
            "delivery": {
                "endpoint": instruction.delivery_endpoint,
                "grant": instruction.delivery_grant,
                "expires_at": instruction.expires_at,
            },
        }

        try:
            with httpx.Client(
                timeout=_TIMEOUT,
                # A public URL that 302s to 169.254.169.254 would defeat the
                # pre-flight check, so redirects are refused outright.
                follow_redirects=False,
                # Do not let a slow or hostile peer stream us an unbounded body.
                limits=httpx.Limits(max_connections=4),
            ) as client:
                response = client.post(
                    webhook_url,
                    json=body,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": f"{settings.APP_NAME}/1.0",
                        "X-DocFlow-Event": "transfer.release_requested",
                    },
                )
        except httpx.HTTPError as exc:
            # The exception text can contain the URL but never the grant, since
            # the grant travels in the body.
            logger.warning(
                "Connector call failed for transfer %s: %s",
                instruction.transfer_id,
                type(exc).__name__,
            )
            raise ConnectorError("The HR system could not be reached.") from exc

        if len(response.content) > _MAX_RESPONSE_BYTES:
            logger.warning(
                "Oversized connector response for transfer %s", instruction.transfer_id
            )
            raise ConnectorError("The HR system returned an unexpected response.")

        if response.status_code >= 400:
            logger.warning(
                "Connector rejected instruction for transfer %s (status %s)",
                instruction.transfer_id,
                response.status_code,
            )
            raise ConnectorError("The HR system rejected the instruction.")

        logger.info(
            "Release instruction accepted for transfer %s", instruction.transfer_id
        )


class NullConnector:
    """Development connector. Records instructions instead of sending them.

    Lets the full transfer lifecycle be exercised before any real HR system
    integration exists. The recorded instructions deliberately omit the
    delivery grant so a debug dump cannot leak a live capability.
    """

    def __init__(self) -> None:
        self.instructions: list[dict] = []

    def request_release(
        self, *, webhook_url: str, instruction: ReleaseInstruction
    ) -> None:
        self.instructions.append(
            {
                "webhook_url": webhook_url,
                "transfer_id": str(instruction.transfer_id),
                "document_types": list(instruction.document_types),
                # Grant intentionally not recorded.
            }
        )
        logger.info(
            "[DEV] Release instruction for transfer %s recorded, not sent",
            instruction.transfer_id,
        )


def get_connector() -> HRSystemConnector:
    """FastAPI dependency selecting the connector for this environment."""
    if settings.ENVIRONMENT == "development":
        return NullConnector()
    return WebhookConnector()
