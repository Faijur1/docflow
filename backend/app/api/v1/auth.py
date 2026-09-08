"""Authentication endpoints: registration and API key management."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.api.deps import CurrentCompany, RequireScope, get_auth_service
from app.core.rate_limit import limit_authentication, limit_registration
from app.schemas.auth import (
    ApiKeyCreateRequest,
    ApiKeyIssuedResponse,
    ApiKeyPublic,
    AuthContextResponse,
    CompanyPublic,
    CompanyRegistrationRequest,
    RegistrationResponse,
)
from app.services.auth_service import AuthService

router = APIRouter()


@router.post(
    "/register",
    response_model=RegistrationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a company",
    dependencies=[Depends(limit_registration)],
)
async def register_company(
    payload: CompanyRegistrationRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> RegistrationResponse:
    """Register a new employer and issue its first API key.

    The company starts in 'pending_verification'. The key is returned here and
    nowhere else, and will not authenticate until an operator verifies the
    company.
    """
    company, key_row, plaintext = auth_service.register_company(payload)

    return RegistrationResponse(
        company=CompanyPublic(**company),
        initial_key=ApiKeyIssuedResponse(
            key=ApiKeyPublic(**key_row),
            plaintext_key=plaintext,
        ),
    )


@router.get(
    "/me",
    response_model=AuthContextResponse,
    summary="Describe the current credential",
    dependencies=[Depends(limit_authentication)],
)
async def read_current_context(
    context: CurrentCompany,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthContextResponse:
    """Return the company and scopes this request authenticated as."""
    company = auth_service.get_company(context.company_id)
    return AuthContextResponse(
        company=CompanyPublic(**company),
        api_key_id=context.api_key_id,
        scopes=sorted(context.scopes),
    )


@router.post(
    "/api-keys",
    response_model=ApiKeyIssuedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Issue an additional API key",
)
async def create_api_key(
    payload: ApiKeyCreateRequest,
    context: Annotated[CurrentCompany, Depends(RequireScope("keys:manage"))],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> ApiKeyIssuedResponse:
    """Mint a key for the authenticated company.

    company_id comes from the credential, never from the payload, so a caller
    cannot mint a key for someone else.
    """
    key_row, plaintext = auth_service.issue_api_key(context.company_id, payload)
    return ApiKeyIssuedResponse(key=ApiKeyPublic(**key_row), plaintext_key=plaintext)


@router.get(
    "/api-keys",
    response_model=list[ApiKeyPublic],
    summary="List this company's API keys",
)
async def list_api_keys(
    context: Annotated[CurrentCompany, Depends(RequireScope("keys:manage"))],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> list[ApiKeyPublic]:
    """Metadata only. Hashes and secrets are never returned."""
    return auth_service.list_api_keys(context.company_id)


@router.delete(
    "/api-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an API key",
)
async def revoke_api_key(
    key_id: UUID,
    context: Annotated[CurrentCompany, Depends(RequireScope("keys:manage"))],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> None:
    """Revoke a key owned by the authenticated company.

    A key belonging to another tenant yields 404, identical to a key that does
    not exist.
    """
    auth_service.revoke_api_key(context.company_id, key_id)
