"""Accepted document formats, identified by content rather than by claim.

WHY MAGIC BYTES AND NOT THE FILENAME OR CONTENT-TYPE
---------------------------------------------------
Both of those are supplied by the caller. A file named report.pdf sent with
Content-Type: application/pdf establishes only that someone typed that, and the
platform is handing whatever it accepts to a different company that trusts it
precisely because it sat in the middle.

Reading the first bytes establishes what the file actually claims to be at the
format level. That is a floor, not a ceiling: a genuine PDF can still be
hostile, which is why malware scanning is recorded as a launch blocker in
docs/DESIGN_secure_document_transfer.md and is not satisfied by this module.
"""

from __future__ import annotations

# (label, signature, offset). Order matters only for readability; the
# signatures are unambiguous.
_SIGNATURES: tuple[tuple[str, bytes], ...] = (
    # %PDF-
    ("application/pdf", b"%PDF-"),
    # PNG's 8-byte header, including the CRLF/EOF trap that detects a file
    # mangled by a text-mode transfer.
    ("image/png", b"\x89PNG\r\n\x1a\n"),
    # JPEG SOI plus the first marker byte. Covers JFIF, Exif and raw variants,
    # which differ from byte four onwards.
    ("image/jpeg", b"\xff\xd8\xff"),
)

# What a person should be told they may send.
ACCEPTED_DESCRIPTION = "PDF, PNG or JPEG"


def detect_document_type(blob: bytes) -> str | None:
    """Return the media type of an accepted document, or None.

    None means "not one of the formats this platform carries" - it does not
    distinguish an empty file from a Word document from an executable, because
    the caller does not act differently on those and the distinction is worth
    nothing to a legitimate uploader.
    """
    for media_type, signature in _SIGNATURES:
        if blob.startswith(signature):
            return media_type
    return None
