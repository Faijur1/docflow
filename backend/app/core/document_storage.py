"""Object storage for document bytes held in transit.

WHAT GOES IN HERE IS ALREADY ENCRYPTED
--------------------------------------
This module stores and retrieves opaque blobs. It does not encrypt, does not
decrypt, and never sees a key: document_crypto owns that, and keeping the two
apart means a bug here cannot quietly become a bug about key handling.

THE PATH IS NOT A FILENAME
--------------------------
Object keys are built from identifiers the platform already holds, plus random
bytes. They never contain the uploaded filename, because a filename chosen by HR
routinely contains the employee's name - and object keys travel into storage
access logs, error messages and support tickets, which is a poor place for
someone's name to arrive by accident.

THE BUCKET IS A SEPARATE SECURITY SURFACE
-----------------------------------------
Every table in this database has RLS forced with no policies, so only the
service role reaches data. That posture does NOT extend to storage. The bucket
is created private and is only ever reached through the service-role client
here; nothing in the browser is given a URL to it.
"""

from __future__ import annotations

import logging
import secrets
from uuid import UUID

from app.core.config import settings
from app.db.session import get_service_client

logger = logging.getLogger(__name__)


class DocumentStorageError(Exception):
    """Raised when a document blob cannot be stored, fetched or removed."""


# Whether this process has already ensured the bucket exists. Creating it is
# idempotent in effect but costs a round trip, and the answer cannot change
# under us in a way that matters.
_bucket_ready = False


def _bucket() -> str:
    return settings.DOCUMENT_BUCKET


def _ensure_bucket() -> None:
    """Create the bucket if it is missing, private.

    Creating on demand rather than requiring a manual setup step, because the
    alternative is an endpoint that fails on a fresh deployment with an error
    about a bucket nobody was told to make. Private is not a default worth
    relying on, so it is stated.
    """
    global _bucket_ready
    if _bucket_ready:
        return

    client = get_service_client()
    try:
        existing = {b.name for b in client.storage.list_buckets()}
        if _bucket() not in existing:
            client.storage.create_bucket(
                _bucket(),
                options={
                    "public": False,
                    "file_size_limit": settings.UPLOAD_MAX_BYTES,
                },
            )
            logger.info("Created private document bucket %s", _bucket())
    except Exception as exc:  # noqa: BLE001 - provider raises several types
        # A racing worker that created it first is not an error.
        if "already exists" not in str(exc).lower():
            raise DocumentStorageError("Document storage is unavailable.") from exc

    _bucket_ready = True


def build_path(transfer_id: UUID, document_type: str) -> str:
    """An opaque key for one document.

    The random suffix means a path cannot be guessed from the transfer id and
    document type alone, and that a re-upload after a deletion never collides
    with the key of the object that was removed.
    """
    return f"transfers/{transfer_id}/{document_type}/{secrets.token_urlsafe(16)}"


def store(path: str, blob: bytes) -> None:
    """Write one encrypted blob."""
    _ensure_bucket()
    try:
        get_service_client().storage.from_(_bucket()).upload(
            path,
            blob,
            {"content-type": "application/octet-stream", "upsert": "false"},
        )
    except Exception as exc:  # noqa: BLE001 - provider raises several types
        logger.error("Failed to store document blob at %s", path)
        raise DocumentStorageError("The document could not be stored.") from exc


def fetch(path: str) -> bytes:
    """Read one encrypted blob."""
    try:
        return get_service_client().storage.from_(_bucket()).download(path)
    except Exception as exc:  # noqa: BLE001 - provider raises several types
        logger.error("Failed to fetch document blob at %s", path)
        raise DocumentStorageError("The document could not be retrieved.") from exc


def remove(path: str) -> None:
    """Delete one blob.

    Deliberately forgiving: an object that is already gone is the desired end
    state, and a retention sweep that halts on the first missing object would
    leave every later one in place. The key is destroyed in the database
    regardless, which is what makes a surviving copy inert.
    """
    try:
        get_service_client().storage.from_(_bucket()).remove([path])
    except Exception as exc:  # noqa: BLE001 - provider raises several types
        logger.warning("Could not remove document blob at %s: %s", path, type(exc).__name__)
