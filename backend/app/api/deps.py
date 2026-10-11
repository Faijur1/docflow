"""Shared FastAPI dependencies: authentication, scopes, and tenant scoping.

THE TENANT ISOLATION CONTRACT
-----------------------------
Row Level Security denies every role, and the backend holds a service-role key
that bypasses RLS. There is therefore no database-level barrier between tenants.
This module is that barrier. Three rules make it work, and every endpoint in the
application must follow all three:

  1. A company_id NEVER comes from the request. Not from the body, not from a
     query parameter, not from a path segment, not from a header, and not from
     a session token. It comes only from `AuthContext`, which is derived from a
     verified credential and re-checked against the database.

  2. Every query is filtered by the authenticated company_id as part of the
     query itself - never fetched first and checked afterwards.

  3. When a resource is addressed by id, ownership is re-verified before it is
     returned, and a failure is a 404, not a 403. A 403 confirms the resource
     exists, which leaks the existence of another tenant's data.

TWO CREDENTIALS, ONE CONTEXT
----------------------------
A session cookie authenticates a person; an API key authenticates a machine.
Both produce an AuthContext, and downstream code does not care which - except
the audit trail, which records actor_type so the two stay distinguishable.

NOTE ON `def` RATHER THAN `async def`: these dependencies hash with Argon2 and
call the database, both blocking. Declared `def`, FastAPI runs them in a
threadpool instead of on the event loop.
"""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from supabase import Client

from app.core.config import settings
from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.core.rate_limit import FixedWindowLimiter, RateLimitExceeded
from app.core.sessions import InvalidSessionError, read_session
from app.db.session import get_db
from app.services.audit_service import AuditService
from app.services.auth_service import AuthContext, AuthService
from app.services.user_service import UserService, scopes_for_role

logger = logging.getLogger(__name__)

# auto_error=False so a missing header reaches our own handler and produces the
# same generic 401 as a bad key, with our error envelope rather than Starlette's.
_bearer_scheme = HTTPBearer(auto_error=False, description="API key as a bearer token")

# Methods that change state. A cookie-authenticated request making one of these
# must also carry the CSRF header.
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# The value the portal sends. Any non-empty custom header would do - the
# protection comes from a cross-origin caller being unable to set one at all.
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "DocFlowPortal"


class AuthenticationError(Exception):
    """Raised for every authentication failure, with one generic message."""

    status_code = status.HTTP_401_UNAUTHORIZED
    message = "Invalid or missing credentials."


class CsrfError(Exception):
    """Raised when a cookie-authenticated write arrives without the CSRF header."""

    status_code = status.HTTP_403_FORBIDDEN
    message = "This request could not be verified. Please reload and try again."


def get_db_client(db: Annotated[Client, Depends(get_db)]) -> Client:
    """The service-role Supabase client. Overridable in tests."""
    return db


def get_auth_service(db: Annotated[Client, Depends(get_db_client)]) -> AuthService:
    return AuthService(db)


def get_audit_service(db: Annotated[Client, Depends(get_db_client)]) -> AuditService:
    return AuditService(db)


def get_user_service(db: Annotated[Client, Depends(get_db_client)]) -> UserService:
    return UserService(db)


def _require_csrf_header(request: Request) -> None:
    """Second, independent line of defence against cross-site request forgery.

    SameSite=Strict already stops the browser attaching the session cookie to a
    request originating from another site. This adds a control that does not
    depend on it: a cross-origin HTML form cannot set a custom header at all,
    and a cross-origin fetch that tries is stopped by the CORS preflight, which
    only permits our own origins.

    Bearer-token requests are exempt. A browser never attaches an Authorization
    header on its own, so an API key was never forgeable this way.
    """
    if request.method not in _UNSAFE_METHODS:
        return
    if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        logger.warning(
            "Rejected a cookie-authenticated %s without the CSRF header",
            request.method,
        )
        raise CsrfError


def get_auth_context(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    user_service: Annotated[UserService, Depends(get_user_service)],
) -> AuthContext:
    """Authenticate the request and return its tenant context.

    The session cookie is tried first, because a browser sends it on every
    request while a bearer token is deliberate. Only one credential is ever
    used; there is no path that merges them.
    """
    session_context = _context_from_session(request, user_service)
    if session_context is not None:
        _require_csrf_header(request)
        _stamp_request_state(request, session_context)
        return session_context

    if credentials is None or not credentials.credentials:
        raise AuthenticationError

    context = auth_service.authenticate(credentials.credentials)
    if context is None:
        # The service already logged the specific reason. The client is told
        # nothing beyond "no".
        raise AuthenticationError

    _stamp_request_state(request, context)
    return context


def _context_from_session(
    request: Request, user_service: UserService
) -> AuthContext | None:
    """Build a context from the session cookie, or None if there is no usable one.

    A missing cookie returns None so the caller can fall through to API-key
    authentication. A present-but-invalid cookie also returns None, so an
    expired session does not block a bearer token on the same request.
    """
    raw = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if not raw:
        return None

    try:
        claims = read_session(raw, expect="company_user")
    except InvalidSessionError:
        return None

    # The user is re-read on every request, so a disabled account or a changed
    # role takes effect immediately rather than whenever the token expires.
    user = user_service.load_company_user(claims.subject_id)
    if user is None:
        logger.info("Session presented for a user that is disabled or gone")
        return None

    # A password reset moves sessions_valid_from forward, which refuses every
    # session issued before it. Sessions are signed tokens rather than rows, so
    # this cutoff is what stands in for deleting them.
    if _issued_before_cutoff(claims.issued_at, user.get("sessions_valid_from")):
        logger.info("Session refused: issued before the account cutoff")
        return None

    # The company comes from the USER ROW, never from the token alone.
    if str(user["company_id"]) != str(claims.company_id):
        logger.warning("Session company mismatch for user %s", claims.subject_id)
        return None

    company = user_service.load_company(user["company_id"])
    if company is None:
        return None

    return AuthContext(
        company_id=UUID(company["id"]),
        company_name=company["legal_name"],
        company_status=company["status"],
        # Scopes derive from the CURRENT role in the database, not the token, so
        # a demotion applies on the next request.
        scopes=scopes_for_role(user["role"]),
        actor_type="company_user",
        actor_id=UUID(user["id"]),
        user_id=UUID(user["id"]),
        user_email=user["email"],
        role=user["role"],
        location_id=(
            UUID(user["location_id"]) if user.get("location_id") else None
        ),
    )


def _issued_before_cutoff(issued_at, cutoff: str | None) -> bool:
    """True when a session predates the account's validity cutoff.

    An unreadable cutoff refuses the session: on a request path, a value we
    cannot interpret must not be treated as permission.
    """
    if not cutoff:
        return False
    from datetime import datetime, timezone

    try:
        moment = datetime.fromisoformat(cutoff)
    except (ValueError, TypeError):
        logger.warning("Unparseable sessions_valid_from; refusing the session")
        return True
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return issued_at < moment


def _stamp_request_state(request: Request, context: AuthContext) -> None:
    """Expose the tenant to logging without threading it through every call."""
    request.state.company_id = str(context.company_id)
    request.state.actor_type = context.actor_type
    if context.api_key_id:
        request.state.api_key_id = str(context.api_key_id)


CurrentCompany = Annotated[AuthContext, Depends(get_auth_context)]


def RequireScope(scope: str):
    """Build a dependency enforcing that the caller carries a given scope.

    A closure factory, not a callable class: FastAPI resolves type hints via a
    dependency's __globals__, which a class instance lacks, so under postponed
    annotation evaluation an instance's parameters are misread as body fields.
    """

    def dependency(context: CurrentCompany) -> AuthContext:
        if not context.has_scope(scope):
            # Identify the credential without disclosing it: a key prefix is
            # non-secret, and a user id is opaque.
            who = context.key_prefix or f"user {context.user_id}"
            logger.info("%s lacks required scope %s", who, scope)
            raise PermissionDeniedError(
                f"This credential lacks the required permission: {scope}"
            )
        return context

    return dependency


def RequireVerifiedCompany():  # noqa: N802  (dependency factory, not a class)
    """Enforce the verification gate on anything that moves employee data.

    An unverified company can sign in and see its own status - and nothing else.
    The API-key path already refuses unverified companies at authentication; a
    session must be refused here instead, because a person is allowed to sign in
    precisely so they can be told they are still waiting.
    """

    def dependency(context: CurrentCompany) -> AuthContext:
        if context.company_status != "verified":
            logger.info(
                "Blocked action for company %s in status %s",
                context.company_id,
                context.company_status,
            )
            raise PermissionDeniedError(
                "Your company is not yet verified. You will be emailed when the "
                "review is complete."
            )
        return context

    return dependency


def RateLimitByCompany(limit: int, window_seconds: int, bucket: str):  # noqa: N802
    """Rate limit keyed by the authenticated company rather than by IP address.

    The IP-keyed limiter in core.rate_limit is the right tool for endpoints
    reached before anyone is known - sign-in, registration, the employee's
    consent portal. It is the wrong tool once the caller is authenticated: an
    API client can change egress address at will, so an IP budget barely
    constrains the party whose identity we actually hold.

    Lives here rather than in core.rate_limit because it needs CurrentCompany,
    and core must not import from api.
    """
    limiter = FixedWindowLimiter(limit=limit, window_seconds=window_seconds)

    def dependency(context: CurrentCompany) -> None:
        allowed, retry_after = limiter.check(f"{bucket}:{context.company_id}")
        if not allowed:
            logger.info(
                "Company %s exhausted its %s budget", context.company_id, bucket
            )
            raise RateLimitExceeded(retry_after)

    # Exposed so a test can exhaust one specific bucket and then assert that a
    # given route consults it. The alternative is issuing a full budget of real
    # requests per route, which is slow enough that the wiring ends up untested -
    # and an unwired limiter is precisely the failure this codebase has had.
    dependency.limiter = limiter
    dependency.bucket = bucket

    return dependency


# One shared instance, applied as a route-level dependency.
#
# A singleton rather than RequireVerifiedCompany() per route: FastAPI caches a
# dependency's result per request by the callable's identity, so a fresh closure
# on every route would re-run the check for no benefit. It also gives the gate
# one importable name, which is what makes "is this endpoint gated?" answerable
# by grep - the previous arrangement had the factory defined and applied nowhere,
# and nothing pointed that out.
require_verified_company = RequireVerifiedCompany()


def require_tenant_match(context: AuthContext, *company_ids: UUID | str | None) -> None:
    """Assert the authenticated company is one of the parties to a resource.

    Used for resources with more than one legitimate owner - a transfer belongs
    to both the sending and the receiving company, and both may read it.

    Raises NotFoundError, never PermissionDeniedError: a caller who is not a
    party must not be able to tell the resource exists at all.
    """
    permitted = {str(cid) for cid in company_ids if cid is not None}
    if str(context.company_id) not in permitted:
        logger.warning(
            "Tenant scope violation: company %s attempted access to a resource "
            "owned by %s",
            context.company_id,
            permitted or "{}",
        )
        raise NotFoundError()


def tenant_filter(context: AuthContext) -> dict[str, str]:
    """The company filter to apply to a single-owner query.

    Prefer applying this to the query rather than filtering results in Python:
    a forgotten filter that returns rows is a data leak, while a filter applied
    in the query cannot be forgotten silently.
    """
    return {"company_id": str(context.company_id)}
