"""Password reset request and response shapes.

No response here ever carries a token, a password, or any hint about whether an
account exists.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.hashing import normalize_email
from app.core.password_policy import (
    MAX_LENGTH as PASSWORD_MAX,
    MIN_LENGTH as PASSWORD_MIN,
    describe_failure,
)


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr

    @field_validator("email")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_email(value)


class ResetAcknowledgement(BaseModel):
    """The only answer the request endpoint ever gives.

    Identical whether or not an account matched, because saying otherwise would
    turn the form into a way to test who has an account here.
    """

    message: str = (
        "If that address has an account, we have emailed a link to reset the "
        "password. The link expires shortly and can be used once."
    )


class ResetTokenStatus(BaseModel):
    valid: bool
    # Lets the page send someone to the right sign-in screen afterwards.
    account_type: Literal["company_user", "platform_admin"]


class PasswordResetConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: Annotated[str, Field(min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)]

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        # Same policy as registration, naming every unmet requirement so the
        # page can say what is missing rather than just "invalid".
        problem = describe_failure(value)
        if problem:
            raise ValueError(problem)
        return value
