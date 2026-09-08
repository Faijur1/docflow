"""Shared FastAPI dependencies: authentication, scopes, and tenant scoping.

THE TENANT ISOLATION CONTRACT
-----------------------------
Row Level Security denies every role, and the backend holds a service-role key
that bypasses RLS. There is therefore no database-level barrier between tenants.
This module is that barrier. Three rules make it work, and every endpoint in the
application must follow all three:

  1. A company_id NEVER comes from the request. Not from the body, not from a
     query parameter, not from a path segment, not from a header. It comes only
     from `AuthContext`, which is derived from a verified credential.

  2. Every query is filtered by the authenticated company_id as part of the
     query itself - never fetched first and checked afterwards.

  3. When a resource is addressed by id, ownership is re-verified before it is
     returned, and a failure is a 404, not a 403. A 403 confirms the resource
     exists, which leaks the existence of another tenant's data.
"""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from supabase import Client

from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.db.session import get_db
from app.services.audit_service import AuditService
from app.services.auth_service import AuthContext, AuthService

logger = logging.getLogger(__name__)

# auto_error=False so a missing header reaches our own handler and produces the
# same generic 401 as a bad key, with our error envelope rather than Starlette's.
_bearer_scheme = HTTPBearer(auto_error=False, description="API key as a bearer token")


class AuthenticationError(Exception):
    """Raised for every authentication failure, with one generic message."""

    status_code = status.HTTP_401_UNAUTHORIZED
    message = "Invalid or missing credentials."


def get_db_client(db: Annotated[Client, Depends(get_db)]) -> Client:
    """The service-role Supabase client. Overridable in tests."""
    return db


def get_auth_service(db: Annotated[Client, Depends(get_db_client)]) -> AuthService:
    return AuthService(db)


def get_audit_service(db: Annotated[Client, Depends(get_db_client)]) -> AuditService:
    return AuditService(db)


async def get_auth_context(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthContext:
    """Authenticate the request and return its tenant context.

    This is the only place an AuthContext is ever constructed for a request.
    """
    if credentials is None or not credentials.credentials:
        raise AuthenticationError

    context = auth_service.authenticate(credentials.credentials)
    if context is None:
        # The service already logged the specific reason. The client is told
        # nothing beyond "no".
        raise AuthenticationError

    # Make the tenant available to logging and error handling without threading
    # it through every function signature.
    request.state.company_id = str(context.company_id)
    request.state.api_key_id = str(context.api_key_id)

    return context


CurrentCompany = Annotated[AuthContext, Depends(get_auth_context)]


def RequireScope(scope: str):
    """Build a dependency enforcing that the key carries a given scope.

    A closure factory, not a callable class: FastAPI resolves type hints via a
    dependency's __globals__, which a class instance lacks, so under postponed
    annotation evaluation an instance's parameters are misread as body fields.

    Usage:
        @router.post(
            "/transfers",
            dependencies=[Depends(RequireScope("transfers:write"))],
        )
    """

    async def dependency(context: CurrentCompany) -> AuthContext:
        if not context.has_scope(scope):
            logger.info("Key %s lacks required scope %s", context.key_prefix, scope)
            raise PermissionDeniedError(
                f"This API key lacks the required scope: {scope}"
            )
        return context

    return dependency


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
