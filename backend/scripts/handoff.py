"""Scratch handoff between runtime_test.py and resume_consent.py.

A live consent token has to survive between two processes while a human reads
their inbox. Only its SHA-256 is in the database, so it cannot be recovered
there - that is the design working correctly, not a gap to route around in
production.

THIS IS A STAGING TEST AFFORDANCE AND NOTHING ELSE. The file it writes is a
bearer capability for a real consent decision while it exists, so:

  * it lives outside the repository, under the OS temp directory, never
    anywhere git could pick it up
  * it is written owner-readable only
  * resume_consent.py deletes it the moment the token is spent
  * no application code path imports this module

If a consent token ever needs to persist in production, that is a design
discussion, not a file.
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile

HANDOFF_PATH = pathlib.Path(tempfile.gettempdir()) / "docflow_consent_handoff.json"


def write_handoff(data: dict) -> None:
    """Persist the paused run, owner-readable only."""
    HANDOFF_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        # 0o600: nobody else on the machine can read the token.
        os.chmod(HANDOFF_PATH, 0o600)
    except OSError:
        # Windows may not honour POSIX modes; the temp directory is already
        # per-user there, so this is a best-effort tightening rather than the
        # protection itself.
        pass


def read_handoff() -> dict | None:
    if not HANDOFF_PATH.exists():
        return None
    try:
        return json.loads(HANDOFF_PATH.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def clear_handoff() -> None:
    try:
        HANDOFF_PATH.unlink()
    except FileNotFoundError:
        pass
