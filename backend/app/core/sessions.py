"""Session tokens for people (company users and platform admins).

WHY A COOKIE AND NOT A BEARER TOKEN IN JAVASCRIPT
-------------------------------------------------
A token a browser script can read is a token an XSS can steal. An HttpOnly
cookie is unreadable from JavaScript, so a script injection cannot exfiltrate
the session even though it can still act within the page.

That choice has a cost, and it is paid explicitly: cookies are attached to
requests automatically, which is exactly what makes cross-site request forgery
possible. Two independent controls answer that, in app/api/deps.py:

  * SameSite=Strict, so the browser does not attach the cookie to requests
    originating from another site at all.
  * A required X-Requested-With header on cookie-authenticated writes. A
    cross-origin HTML form cannot set a custom header, and a cross-origin fetch
    that tries is stopped by the CORS preflight.

Either alone would very likely be sufficient. Both together mean a gap in one
does not become a compromise.

WHY THESE ARE SIGNED TOKENS RATHER THAN DATABASE SESSION ROWS
Server-side sessions would allow instant revocation, which is genuinely better.
Signed tokens are used here because the expiry is short and every request
already re-reads the user row - so a disabled account stops working on its next
request regardless. If revocation ever needs to be immediate rather than
next-request, this becomes a sessions table; the interface below would not
change.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

import jwt

from app.core.config import settings

_ALGORITHM = "HS256"

# Distinguishes a company-user token from an admin token so one can never be
# presented where the other is expected, even though both are signed with the
# same key.
SessionKind = Literal["company_user", "platform_admin"]


class InvalidSessionError(Exception):
    """Raised when a session token is missing, malformed, expired or mis-signed."""


@dataclass(frozen=True, slots=True)
class SessionClaims:
    kind: SessionKind
    subject_id: UUID
    # Present only for a company-user session.
    company_id: UUID | None
    role: str | None
    issued_at: datetime
    expires_at: datetime
    jti: str


def issue_session(
    *,
    kind: SessionKind,
    subject_id: UUID,
    company_id: UUID | None = None,
    role: str | None = None,
) -> tuple[str, SessionClaims]:
    """Mint a session token. Returns (encoded, claims)."""
    now = datetime.now(timezone.utc)
    minutes = (
        settings.ADMIN_SESSION_EXPIRE_MINUTES
        if kind == "platform_admin"
        else settings.SESSION_EXPIRE_MINUTES
    )
    expires = now + timedelta(minutes=minutes)

    claims = SessionClaims(
        kind=kind,
        subject_id=subject_id,
        company_id=company_id,
        role=role,
        issued_at=now,
        expires_at=expires,
        # A unique id per token, so a specific session can be named in the audit
        # trail without exposing the token itself.
        jti=secrets.token_urlsafe(12),
    )

    payload = {
        "kind": claims.kind,
        "sub": str(claims.subject_id),
        "cid": str(claims.company_id) if claims.company_id else None,
        "role": claims.role,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
        "jti": claims.jti,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=_ALGORITHM), claims


def read_session(token: str, *, expect: SessionKind) -> SessionClaims:
    """Verify a session token, or raise InvalidSessionError.

    `expect` is required rather than optional: a caller must state which kind of
    session it wants, so an admin token can never satisfy a company-user
    dependency or the reverse.
    """
    if not token or len(token) > 4096:
        raise InvalidSessionError("Malformed session.")

    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            # Pinned: without this, a token could name its own algorithm, which
            # is the classic JWT confusion attack.
            algorithms=[_ALGORITHM],
            options={"require": ["exp", "iat", "sub", "jti"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise InvalidSessionError("Session has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise InvalidSessionError("Session is not valid.") from exc

    if payload.get("kind") != expect:
        raise InvalidSessionError("Session is of the wrong kind.")

    try:
        subject_id = UUID(payload["sub"])
        company_id = UUID(payload["cid"]) if payload.get("cid") else None
    except (KeyError, ValueError, TypeError) as exc:
        raise InvalidSessionError("Session is not valid.") from exc

    if expect == "company_user" and company_id is None:
        raise InvalidSessionError("Session is not valid.")

    return SessionClaims(
        kind=expect,
        subject_id=subject_id,
        company_id=company_id,
        role=payload.get("role"),
        issued_at=datetime.fromtimestamp(payload["iat"], tz=timezone.utc),
        expires_at=datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
        jti=payload["jti"],
    )


def cookie_settings(kind: SessionKind) -> dict:
    """Attributes for the session cookie.

    HttpOnly so script cannot read it, Secure so it never crosses plain HTTP,
    SameSite from configuration - Strict by default, so the browser will not
    attach it to a cross-site request - and Path scoped so it is not sent to
    unrelated routes.

    SameSite is configurable because it decides whether a deployment works at
    all: a portal and an API on different sites need 'none', and Settings
    refuses to start in that shape without it rather than letting every
    request after sign-in arrive anonymous.
    """
    minutes = (
        settings.ADMIN_SESSION_EXPIRE_MINUTES
        if kind == "platform_admin"
        else settings.SESSION_EXPIRE_MINUTES
    )
    attrs = {
        "httponly": True,
        "secure": settings.COOKIE_SECURE,
        "samesite": settings.COOKIE_SAMESITE,
        "max_age": minutes * 60,
        "path": "/",
    }
    if settings.COOKIE_DOMAIN:
        attrs["domain"] = settings.COOKIE_DOMAIN
    return attrs


def cookie_name(kind: SessionKind) -> str:
    return (
        settings.ADMIN_COOKIE_NAME
        if kind == "platform_admin"
        else settings.SESSION_COOKIE_NAME
    )
