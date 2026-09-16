"""Encryption for document bytes held in transit.

Round-tripping is the least interesting property here. What matters is what
happens when something is wrong: a tampered ciphertext, key material moved
between rows, a missing master key. Each of those has to fail, and fail the same
way, because the consequence of any of them silently succeeding is the wrong
person's employment documents handed to a company that trusted us.
"""

from __future__ import annotations

import base64

import pytest

from app.core import document_crypto
from app.core.document_crypto import (
    DocumentCryptoError,
    MissingEncryptionKeyError,
    decrypt_document,
    encrypt_document,
    generate_master_key,
)

TRANSFER = "11111111-1111-1111-1111-111111111111"
OTHER_TRANSFER = "22222222-2222-2222-2222-222222222222"
DOC = "form_16"
PLAINTEXT = b"%PDF-1.7\nnot a real pdf, but bytes are bytes\n"


@pytest.fixture(autouse=True)
def master_key(monkeypatch):
    """A fresh master key per test, never the developer's real one."""
    key = generate_master_key()
    monkeypatch.setattr(
        document_crypto.settings, "DOCUMENT_ENCRYPTION_KEY", key, raising=False
    )
    return key


def _roundtrip(plaintext: bytes = PLAINTEXT) -> bytes:
    sealed = encrypt_document(plaintext, transfer_id=TRANSFER, document_type=DOC)
    return decrypt_document(
        sealed.ciphertext,
        wrapped_key=sealed.wrapped_key,
        nonce=sealed.nonce,
        transfer_id=TRANSFER,
        document_type=DOC,
    )


# -----------------------------------------------------------------------------
# It works
# -----------------------------------------------------------------------------


def test_a_document_survives_the_round_trip() -> None:
    assert _roundtrip() == PLAINTEXT


def test_an_empty_document_round_trips() -> None:
    assert _roundtrip(b"") == b""


def test_a_large_document_round_trips() -> None:
    """At the configured ceiling, not a token payload."""
    big = b"x" * (5 * 1024 * 1024)
    assert _roundtrip(big) == big


def test_the_ciphertext_is_not_the_plaintext() -> None:
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    assert PLAINTEXT not in sealed.ciphertext
    assert sealed.ciphertext != PLAINTEXT


# -----------------------------------------------------------------------------
# Every document gets its own key
# -----------------------------------------------------------------------------


def test_the_same_bytes_encrypt_differently_every_time() -> None:
    """Fresh data key and nonce per call.

    Identical ciphertext for identical input would leak that two companies sent
    the same document - a fact about employees that we are not entitled to
    disclose by accident.
    """
    a = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    b = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    assert a.ciphertext != b.ciphertext
    assert a.wrapped_key != b.wrapped_key
    assert a.nonce != b.nonce


def test_the_wrapped_key_is_not_the_master_key(master_key) -> None:
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    assert base64.b64decode(master_key) not in base64.b64decode(sealed.wrapped_key)


# -----------------------------------------------------------------------------
# It is bound to its row
# -----------------------------------------------------------------------------


def test_a_ciphertext_cannot_be_moved_to_another_transfer() -> None:
    """Swapping storage paths between rows must fail, not deliver the wrong file."""
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    with pytest.raises(DocumentCryptoError):
        decrypt_document(
            sealed.ciphertext,
            wrapped_key=sealed.wrapped_key,
            nonce=sealed.nonce,
            transfer_id=OTHER_TRANSFER,
            document_type=DOC,
        )


def test_a_ciphertext_cannot_be_read_as_another_document_type() -> None:
    """A Form 16 must not be collectable as an experience letter."""
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    with pytest.raises(DocumentCryptoError):
        decrypt_document(
            sealed.ciphertext,
            wrapped_key=sealed.wrapped_key,
            nonce=sealed.nonce,
            transfer_id=TRANSFER,
            document_type="experience_letter",
        )


# -----------------------------------------------------------------------------
# Tampering is detected
# -----------------------------------------------------------------------------


def test_a_modified_ciphertext_is_refused() -> None:
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    tampered = bytearray(sealed.ciphertext)
    tampered[0] ^= 0x01
    with pytest.raises(DocumentCryptoError):
        decrypt_document(
            bytes(tampered),
            wrapped_key=sealed.wrapped_key,
            nonce=sealed.nonce,
            transfer_id=TRANSFER,
            document_type=DOC,
        )


def test_a_truncated_ciphertext_is_refused() -> None:
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    with pytest.raises(DocumentCryptoError):
        decrypt_document(
            sealed.ciphertext[:-1],
            wrapped_key=sealed.wrapped_key,
            nonce=sealed.nonce,
            transfer_id=TRANSFER,
            document_type=DOC,
        )


def test_a_modified_wrapped_key_is_refused() -> None:
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    raw = bytearray(base64.b64decode(sealed.wrapped_key))
    raw[-1] ^= 0x01
    with pytest.raises(DocumentCryptoError):
        decrypt_document(
            sealed.ciphertext,
            wrapped_key=base64.b64encode(bytes(raw)).decode(),
            nonce=sealed.nonce,
            transfer_id=TRANSFER,
            document_type=DOC,
        )


@pytest.mark.parametrize("bad", ["", "not base64!!", "AAAA", "x" * 8])
def test_malformed_key_material_is_refused(bad) -> None:
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    with pytest.raises(DocumentCryptoError):
        decrypt_document(
            sealed.ciphertext,
            wrapped_key=bad,
            nonce=sealed.nonce,
            transfer_id=TRANSFER,
            document_type=DOC,
        )


def test_a_key_from_a_different_deployment_cannot_decrypt(monkeypatch) -> None:
    """Crypto-shredding relies on this: without the key, ciphertext is inert."""
    sealed = encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    monkeypatch.setattr(
        document_crypto.settings,
        "DOCUMENT_ENCRYPTION_KEY",
        generate_master_key(),
        raising=False,
    )
    with pytest.raises(DocumentCryptoError):
        decrypt_document(
            sealed.ciphertext,
            wrapped_key=sealed.wrapped_key,
            nonce=sealed.nonce,
            transfer_id=TRANSFER,
            document_type=DOC,
        )


# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "not base64", "AAAA"])
def test_a_missing_or_invalid_master_key_fails_with_a_named_setting(
    monkeypatch, value
) -> None:
    """Naming the setting, not raising from inside a cipher."""
    monkeypatch.setattr(
        document_crypto.settings, "DOCUMENT_ENCRYPTION_KEY", value, raising=False
    )
    with pytest.raises(MissingEncryptionKeyError) as refused:
        encrypt_document(PLAINTEXT, transfer_id=TRANSFER, document_type=DOC)
    assert "DOCUMENT_ENCRYPTION_KEY" in str(refused.value)


def test_generated_keys_are_the_right_shape() -> None:
    key = generate_master_key()
    assert len(base64.b64decode(key, validate=True)) == 32
    assert generate_master_key() != generate_master_key()
