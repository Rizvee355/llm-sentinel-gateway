"""Administrative routes protected strictly by dedicated admin authentication."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field

from sentinel.api.dependencies import get_auth_service, get_request_id, require_admin
from sentinel.core.exceptions import ValidationError
from sentinel.core.models import ProviderId
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthService
from sentinel.modules.credentials import VaultCredentialResolver

router = APIRouter(
    prefix="/v1/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


class CreateUserRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    email: str | None = Field(default=None, max_length=255)


class UserResponse(BaseModel):
    id: str
    name: str
    email: str | None
    is_active: bool
    created_at: datetime


class IssueApiKeyRequest(BaseModel):
    user_id: str
    name: str = Field(min_length=1, max_length=128)
    scopes: list[str] | None = None
    allowed_models: list[str] | None = None
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=100_000)
    max_concurrency: int | None = Field(default=None, ge=1, le=1000)
    expires_at: datetime | None = None


class ApiKeyMetadataResponse(BaseModel):
    id: str
    user_id: str
    name: str
    key_prefix: str
    scopes: list[str]
    allowed_models: list[str] | None
    rate_limit_rpm: int | None
    max_concurrency: int | None
    is_revoked: bool
    revoked_at: datetime | None
    expires_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime


class IssuedApiKeyResponse(BaseModel):
    api_key: str
    metadata: ApiKeyMetadataResponse


class StoreVaultCredentialRequest(BaseModel):
    provider: ProviderId
    label: str = Field(default="default", min_length=1, max_length=64)
    api_key: str | None = None
    aws_region: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_session_token: str | None = None
    use_default_aws_chain: bool = False


class VaultCredentialMetadataResponse(BaseModel):
    id: str
    provider: str
    label: str
    key_version: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class RotateVaultKeysRequest(BaseModel):
    target_key_version: str | None = None


class AuditEventResponse(BaseModel):
    id: str
    created_at: datetime
    event_type: str
    actor_type: str
    actor_id: str | None
    request_id: str | None
    outcome: str
    resource_type: str | None
    resource_id: str | None
    metadata: dict[str, Any]


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: CreateUserRequest,
    request: Request,
    auth: AuthService = Depends(get_auth_service),
) -> UserResponse:
    user = auth.create_user(
        name=payload.name,
        email=payload.email,
        request_id=get_request_id(request),
    )
    return UserResponse(
        id=user.id,
        name=user.name,
        email=user.email,
        is_active=user.is_active,
        created_at=user.created_at,
    )


@router.get("/users", response_model=list[UserResponse])
async def list_users(auth: AuthService = Depends(get_auth_service)) -> list[UserResponse]:
    return [
        UserResponse(
            id=u.id,
            name=u.name,
            email=u.email,
            is_active=u.is_active,
            created_at=u.created_at,
        )
        for u in auth.list_users()
    ]


@router.post("/api-keys", response_model=IssuedApiKeyResponse, status_code=status.HTTP_201_CREATED)
async def issue_api_key(
    payload: IssueApiKeyRequest,
    request: Request,
    auth: AuthService = Depends(get_auth_service),
) -> IssuedApiKeyResponse:
    issued = auth.issue_api_key(
        user_id=payload.user_id,
        name=payload.name,
        scopes=payload.scopes,
        allowed_models=payload.allowed_models,
        rate_limit_rpm=payload.rate_limit_rpm,
        max_concurrency=payload.max_concurrency,
        expires_at=payload.expires_at,
        request_id=get_request_id(request),
    )
    m = issued.metadata
    return IssuedApiKeyResponse(
        api_key=issued.raw_key,
        metadata=ApiKeyMetadataResponse(
            id=m.id,
            user_id=m.user_id,
            name=m.name,
            key_prefix=m.key_prefix,
            scopes=m.scopes,
            allowed_models=m.allowed_models,
            rate_limit_rpm=m.rate_limit_rpm,
            max_concurrency=m.max_concurrency,
            is_revoked=m.is_revoked,
            revoked_at=m.revoked_at,
            expires_at=m.expires_at,
            last_used_at=m.last_used_at,
            created_at=m.created_at,
        ),
    )


@router.get("/api-keys", response_model=list[ApiKeyMetadataResponse])
async def list_api_keys(
    user_id: str | None = None,
    auth: AuthService = Depends(get_auth_service),
) -> list[ApiKeyMetadataResponse]:
    return [
        ApiKeyMetadataResponse(
            id=m.id,
            user_id=m.user_id,
            name=m.name,
            key_prefix=m.key_prefix,
            scopes=m.scopes,
            allowed_models=m.allowed_models,
            rate_limit_rpm=m.rate_limit_rpm,
            max_concurrency=m.max_concurrency,
            is_revoked=m.is_revoked,
            revoked_at=m.revoked_at,
            expires_at=m.expires_at,
            last_used_at=m.last_used_at,
            created_at=m.created_at,
        )
        for m in auth.list_api_keys(user_id=user_id)
    ]


@router.post("/api-keys/{key_id}/revoke", response_model=ApiKeyMetadataResponse)
async def revoke_api_key(
    key_id: str,
    request: Request,
    auth: AuthService = Depends(get_auth_service),
) -> ApiKeyMetadataResponse:
    m = auth.revoke_api_key(key_id, request_id=get_request_id(request))
    return ApiKeyMetadataResponse(
        id=m.id,
        user_id=m.user_id,
        name=m.name,
        key_prefix=m.key_prefix,
        scopes=m.scopes,
        allowed_models=m.allowed_models,
        rate_limit_rpm=m.rate_limit_rpm,
        max_concurrency=m.max_concurrency,
        is_revoked=m.is_revoked,
        revoked_at=m.revoked_at,
        expires_at=m.expires_at,
        last_used_at=m.last_used_at,
        created_at=m.created_at,
    )


@router.post(
    "/credentials",
    response_model=VaultCredentialMetadataResponse,
    status_code=status.HTTP_201_CREATED,
)
async def store_vault_credential(
    payload: StoreVaultCredentialRequest,
    request: Request,
) -> VaultCredentialMetadataResponse:
    resolver = request.app.state.credential_resolver
    if not isinstance(resolver, VaultCredentialResolver):
        raise ValidationError(
            "Credential vault endpoints require SENTINEL_CREDENTIAL_MODE=vault",
            code="vault_mode_disabled",
        )
    meta = resolver.store_credential(
        provider=payload.provider,
        label=payload.label,
        api_key=payload.api_key,
        aws_region=payload.aws_region,
        aws_access_key_id=payload.aws_access_key_id,
        aws_secret_access_key=payload.aws_secret_access_key,
        aws_session_token=payload.aws_session_token,
        use_default_aws_chain=payload.use_default_aws_chain,
        request_id=get_request_id(request),
    )
    return VaultCredentialMetadataResponse(
        id=meta.id,
        provider=meta.provider,
        label=meta.label,
        key_version=meta.key_version,
        is_active=meta.is_active,
        created_at=meta.created_at,
        updated_at=meta.updated_at,
    )


@router.get("/credentials", response_model=list[VaultCredentialMetadataResponse])
async def list_vault_credentials(request: Request) -> list[VaultCredentialMetadataResponse]:
    resolver = request.app.state.credential_resolver
    if not isinstance(resolver, VaultCredentialResolver):
        raise ValidationError(
            "Credential vault endpoints require SENTINEL_CREDENTIAL_MODE=vault",
            code="vault_mode_disabled",
        )
    return [
        VaultCredentialMetadataResponse(
            id=m.id,
            provider=m.provider,
            label=m.label,
            key_version=m.key_version,
            is_active=m.is_active,
            created_at=m.created_at,
            updated_at=m.updated_at,
        )
        for m in resolver.list_metadata()
    ]


@router.post("/credentials/rotate")
async def rotate_vault_credentials(
    payload: RotateVaultKeysRequest,
    request: Request,
) -> dict[str, int | str]:
    resolver = request.app.state.credential_resolver
    if not isinstance(resolver, VaultCredentialResolver):
        raise ValidationError(
            "Credential vault endpoints require SENTINEL_CREDENTIAL_MODE=vault",
            code="vault_mode_disabled",
        )
    rotated = resolver.rotate_all(
        target_key_version=payload.target_key_version,
        request_id=get_request_id(request),
    )
    return {"rotated_count": rotated, "status": "ok"}


@router.get("/audit-events", response_model=list[AuditEventResponse])
async def list_audit_events(
    request: Request,
    event_type: str | None = None,
    request_id: str | None = None,
    limit: int = 100,
) -> list[AuditEventResponse]:
    audit: AuditService = request.app.state.audit_service
    return [
        AuditEventResponse(
            id=e.id,
            created_at=e.created_at,
            event_type=e.event_type,
            actor_type=e.actor_type,
            actor_id=e.actor_id,
            request_id=e.request_id,
            outcome=e.outcome,
            resource_type=e.resource_type,
            resource_id=e.resource_id,
            metadata=e.metadata,
        )
        for e in audit.list_events(event_type=event_type, request_id=request_id, limit=limit)
    ]
