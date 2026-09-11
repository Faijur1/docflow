"""Password requirements, in one place.

WHY THIS RETURNS A LIST RATHER THAN A BOOLEAN
---------------------------------------------
"Invalid password" tells someone nothing they can act on, so they try another
near-identical password and fail again. Returning every unmet requirement lets
the interface show exactly what is missing, which is the difference between a
form a person can complete and one they abandon.

A NOTE ON THE COMPOSITION RULES
-------------------------------
The upper/lower/digit/symbol requirements are here because they were asked for,
and they are implemented faithfully. It is worth recording that current NIST
guidance advises against mandatory composition rules: they push people towards
predictable shapes like "Password1!" while adding little real entropy, and
symbol requirements are awkward on non-US keyboards.

Length is what actually costs an attacker, which is why the floor is 12 rather
than the 8 that usually accompanies rules like these. If the composition rules
are ever dropped, raise the length floor rather than simply removing them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MIN_LENGTH = 12
MAX_LENGTH = 256

# Anything that is not a letter, a digit, or whitespace. Deliberately broad:
# a narrow list of "allowed" symbols rejects perfectly good passwords typed on
# a keyboard layout we did not think of.
_SYMBOL = re.compile(r"[^A-Za-z0-9\s]")
_UPPER = re.compile(r"[A-Z]")
_LOWER = re.compile(r"[a-z]")
_DIGIT = re.compile(r"[0-9]")


@dataclass(frozen=True, slots=True)
class Requirement:
    """One rule, its human wording, and whether a given password meets it."""

    key: str
    label: str
    met: bool


def evaluate(password: str) -> list[Requirement]:
    """Check a password against every rule. Order is the display order."""
    return [
        Requirement(
            "length",
            f"At least {MIN_LENGTH} characters",
            MIN_LENGTH <= len(password) <= MAX_LENGTH,
        ),
        Requirement("upper", "An uppercase letter", bool(_UPPER.search(password))),
        Requirement("lower", "A lowercase letter", bool(_LOWER.search(password))),
        Requirement("digit", "A number", bool(_DIGIT.search(password))),
        Requirement(
            "symbol",
            "A symbol, such as ! ? @ # or -",
            bool(_SYMBOL.search(password)),
        ),
    ]


def unmet(password: str) -> list[str]:
    """The labels of every requirement this password fails."""
    return [r.label for r in evaluate(password) if not r.met]


def is_acceptable(password: str) -> bool:
    return not unmet(password)


def describe_failure(password: str) -> str:
    """A single sentence naming what is missing, for an API error message."""
    missing = unmet(password)
    if not missing:
        return ""
    if len(password) > MAX_LENGTH:
        # Reported separately: this is a bound, not a missing ingredient, and a
        # very long input is also a way to make hashing expensive.
        return f"Passwords must be {MAX_LENGTH} characters or fewer."
    if len(missing) == 1:
        return f"Your password still needs: {missing[0].lower()}."
    joined = ", ".join(m.lower() for m in missing[:-1])
    return f"Your password still needs: {joined}, and {missing[-1].lower()}."
