"""Password policy and owner-account registration tests."""

from __future__ import annotations

import pytest

from app.core.password_policy import (
    MIN_LENGTH,
    describe_failure,
    evaluate,
    is_acceptable,
    unmet,
)


# -----------------------------------------------------------------------------
# The rules themselves
# -----------------------------------------------------------------------------


def test_a_password_meeting_every_rule_is_accepted() -> None:
    assert is_acceptable("Str0ng-Passw0rd!")


@pytest.mark.parametrize(
    "password,missing",
    [
        ("Sh0rt!Aa", "At least 12 characters"),
        ("str0ng-passw0rd!", "An uppercase letter"),
        ("STR0NG-PASSW0RD!", "A lowercase letter"),
        ("Strong-Password!", "A number"),
        ("Str0ngPassw0rdAb", "A symbol, such as ! ? @ # or -"),
    ],
)
def test_each_rule_is_reported_individually(password: str, missing: str) -> None:
    """The point of the policy: say which requirement is missing, not 'invalid'."""
    assert missing in unmet(password)


def test_every_unmet_rule_is_reported_at_once() -> None:
    """A person should not have to fix one rule at a time."""
    problems = unmet("short")
    assert len(problems) == 4   # length, uppercase, number, symbol
    assert "A lowercase letter" not in problems


def test_failure_message_names_what_is_missing() -> None:
    message = describe_failure("alllowercaseletters")
    assert "uppercase" in message
    assert "number" in message
    assert "symbol" in message
    # Not a bare rejection.
    assert message != "Invalid password."


def test_failure_message_is_empty_when_acceptable() -> None:
    assert describe_failure("Str0ng-Passw0rd!") == ""


def test_a_very_long_password_is_bounded() -> None:
    """An unbounded input is a way to make hashing arbitrarily expensive."""
    assert not is_acceptable("Aa1!" * 200)
    assert "fewer" in describe_failure("Aa1!" * 200)


def test_symbols_are_accepted_broadly() -> None:
    """A narrow allowlist rejects good passwords from other keyboard layouts."""
    for symbol in ["!", "?", "-", "_", "£", "€", "§", "¿", "・"]:
        assert is_acceptable(f"Str0ngPassword{symbol}"), symbol


def test_evaluate_returns_display_order_with_state() -> None:
    results = evaluate("str0ng")
    assert [r.key for r in results] == ["length", "upper", "lower", "digit", "symbol"]
    assert [r.met for r in results] == [False, False, True, True, False]


def test_minimum_length_matches_the_admin_cli() -> None:
    """One floor across the product, so no path creates an account another refuses."""
    assert MIN_LENGTH == 12
