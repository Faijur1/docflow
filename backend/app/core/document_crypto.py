"""Encryption for document bytes held in transit.

WHAT THIS PROTECTS AGAINST, AND WHAT IT DOES NOT
------------------------------------------------
It protects against the realistic failure: the object store being read by
someone who should not read it - a misconfigured bucket, a leaked storage
credential, a backup copied somewhere careless. In every one of those, what an
attacker gets is ciphertext whose key lives in a different system.

It does NOT protect against a compromise of this application, because the master
key is here. Consent notice v2.0.0 says exactly that to the employee - "our
systems are technically able to read it" - and this module must not be described
in a way that implies otherwise. There is no end-to-end option available: the
receiving company holds no key, so somebody in the middle has to be able to
decrypt, and that somebody is us.

ENVELOPE, NOT DIRECT
--------------------
Each document gets its own random data key, and only that key is encrypted under
the master. Two reasons:

  * Rotating the master key means re-wrapping a short key per row, not
    downloading, decrypting, re-encrypting and re-uploading every document.
  * A data key that leaks exposes one document. A master key used directly on
    content would make every document share one failure.

BOUND TO ITS ROW
----------------
Both operations authenticate additional data naming the transfer and document
type. A ciphertext therefore cannot be moved to a different document row and
still decrypt: swapping storage paths produces an authentication failure rather
than the wrong document delivered to someone who trusts us to get this right.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

# AES-GCM standard nonce length. Not configurable: 96 bits is what the mode is
# specified for, and other lengths cost security for no benefit.
_NONCE_BYTES = 12
_KEY_BYTES = 32


class DocumentCryptoError(Exception):
    """Raised when document bytes cannot be encrypted or decrypted."""


class MissingEncryptionKeyError(DocumentCryptoError):
    """The deployment has no master key configured."""


@dataclass(frozen=True, slots=True)
class EncryptedDocument:
    """Ciphertext plus everything needed to decrypt it later, except the master key."""

    ciphertext: bytes
    # base64(nonce || wrapped data key)
    wrapped_key: str
    # base64(nonce used for the document ciphertext)
    nonce: str


def _master_key() -> bytes:
    """The key-wrapping key, from configuration.

    Fails loudly and specifically. A deployment that has enabled uploads without
    a key should find out at the first upload with a message naming the setting,
    not with a TypeError from inside a cipher.
    """
    raw = settings.DOCUMENT_ENCRYPTION_KEY
    if not raw:
        raise MissingEncryptionKeyError(
            "DOCUMENT_ENCRYPTION_KEY is not set; document custody is unavailable."
        )
    try:
        key = base64.b64decode(raw, validate=True)
    except (ValueError, TypeError) as exc:
        raise MissingEncryptionKeyError(
            "DOCUMENT_ENCRYPTION_KEY is not valid base64."
        ) from exc
    if len(key) != _KEY_BYTES:
        raise MissingEncryptionKeyError(
            f"DOCUMENT_ENCRYPTION_KEY must decode to {_KEY_BYTES} bytes, "
            f"got {len(key)}."
        )
    return key


def _aad(transfer_id: str, document_type: str) -> bytes:
    """Additional authenticated data binding a ciphertext to its row.

    Not secret - it is already in the database. Its job is that altering either
    value, or moving a ciphertext to another row, breaks authentication.
    """
    return f"docflow:v1:{transfer_id}:{document_type}".encode("utf-8")


def encrypt_document(
    plaintext: bytes, *, transfer_id: str, document_type: str
) -> EncryptedDocument:
    """Encrypt one document under a fresh per-file key."""
    master = _master_key()

    data_key = os.urandom(_KEY_BYTES)
    aad = _aad(transfer_id, document_type)

    content_nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(data_key).encrypt(content_nonce, plaintext, aad)

    key_nonce = os.urandom(_NONCE_BYTES)
    wrapped = AESGCM(master).encrypt(key_nonce, data_key, aad)

    return EncryptedDocument(
        ciphertext=ciphertext,
        wrapped_key=base64.b64encode(key_nonce + wrapped).decode("ascii"),
        nonce=base64.b64encode(content_nonce).decode("ascii"),
    )


def decrypt_document(
    ciphertext: bytes,
    *,
    wrapped_key: str,
    nonce: str,
    transfer_id: str,
    document_type: str,
) -> bytes:
    """Decrypt one document.

    Every failure - tampered ciphertext, wrong row, corrupt key material,
    truncated input - raises the same DocumentCryptoError. The caller cannot act
    differently on the distinction and an error message that separated them
    would be describing our key handling to whoever provoked it.
    """
    master = _master_key()
    aad = _aad(transfer_id, document_type)

    try:
        packed = base64.b64decode(wrapped_key, validate=True)
        content_nonce = base64.b64decode(nonce, validate=True)
    except (ValueError, TypeError) as exc:
        raise DocumentCryptoError("Stored key material is not readable.") from exc

    if len(packed) <= _NONCE_BYTES or len(content_nonce) != _NONCE_BYTES:
        raise DocumentCryptoError("Stored key material is malformed.")

    key_nonce, wrapped = packed[:_NONCE_BYTES], packed[_NONCE_BYTES:]

    try:
        data_key = AESGCM(master).decrypt(key_nonce, wrapped, aad)
        return AESGCM(data_key).decrypt(content_nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise DocumentCryptoError(
            "Document could not be decrypted: authentication failed."
        ) from exc


def generate_master_key() -> str:
    """A new master key, base64-encoded, for operators setting up a deployment.

    Here rather than in a script so the key length cannot drift away from what
    _master_key() insists on.
    """
    return base64.b64encode(os.urandom(_KEY_BYTES)).decode("ascii")
