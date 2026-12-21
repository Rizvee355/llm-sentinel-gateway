"""Administrative routes protected strictly by dedicated admin authentication."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field

from sentinel.api.dependencies import get_auth_service, get_request_id, require_admin
from sentinel.core.exceptions import ValidationError
from sentinel.core.models import BudgetPeriod, BudgetScope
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
    provider: str = Field(min_length=2, max_length=64)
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


class RegisterPricingRequest(BaseModel):
    provider: str = Field(min_length=2, max_length=64)
    model_id: str = Field(min_length=1, max_length=128)
    input_price_per_million_micro_usd: int = Field(ge=0)
    output_price_per_million_micro_usd: int = Field(ge=0)
    source: str = Field(min_length=1, max_length=512)
    currency: str = "USD"


class PricingVersionResponse(BaseModel):
    id: str
    provider: str
    model_id: str
    version: int
    currency: str
    unit: str
    input_price_per_million_micro_usd: int
    output_price_per_million_micro_usd: int
    source: str
    effective_from: datetime
    effective_to: datetime | None
    is_active: bool
    created_at: datetime


class UsageRecordResponse(BaseModel):
    id: str
    request_id: str
    user_id: str
    api_key_id: str
    provider: str
    model_id: str
    pricing_version_id: str | None
    reservation_id: str | None
    outcome: str
    billing_certainty: str
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_cost_micro_usd: int
    reserved_cost_micro_usd: int
    reported_prompt_tokens: int | None
    reported_completion_tokens: int | None
    reported_total_tokens: int | None
    reconciled_cost_micro_usd: int | None
    latency_ms: int | None
    attempts_count: int
    routing_decision: dict[str, Any]
    created_at: datetime


@router.post("/pricing", response_model=PricingVersionResponse, status_code=status.HTTP_201_CREATED)
async def register_pricing(
    payload: RegisterPricingRequest,
    request: Request,
) -> PricingVersionResponse:
    usage_service = request.app.state.usage_service
    pv = usage_service.register_pricing(
        provider=payload.provider,
        model_id=payload.model_id,
        input_price_per_million_micro_usd=payload.input_price_per_million_micro_usd,
        output_price_per_million_micro_usd=payload.output_price_per_million_micro_usd,
        source=payload.source,
        currency=payload.currency,
        request_id=get_request_id(request),
    )
    return PricingVersionResponse(
        id=pv.id,
        provider=pv.provider,
        model_id=pv.model_id,
        version=pv.version,
        currency=pv.currency,
        unit=pv.unit,
        input_price_per_million_micro_usd=pv.input_price_per_million_micro_usd,
        output_price_per_million_micro_usd=pv.output_price_per_million_micro_usd,
        source=pv.source,
        effective_from=pv.effective_from,
        effective_to=pv.effective_to,
        is_active=pv.is_active,
        created_at=pv.created_at,
    )


@router.get("/pricing", response_model=list[PricingVersionResponse])
async def list_pricing(
    request: Request,
    provider: str | None = None,
    active_only: bool = True,
) -> list[PricingVersionResponse]:
    usage_service = request.app.state.usage_service
    return [
        PricingVersionResponse(
            id=pv.id,
            provider=pv.provider,
            model_id=pv.model_id,
            version=pv.version,
            currency=pv.currency,
            unit=pv.unit,
            input_price_per_million_micro_usd=pv.input_price_per_million_micro_usd,
            output_price_per_million_micro_usd=pv.output_price_per_million_micro_usd,
            source=pv.source,
            effective_from=pv.effective_from,
            effective_to=pv.effective_to,
            is_active=pv.is_active,
            created_at=pv.created_at,
        )
        for pv in usage_service.list_pricing(provider=provider, active_only=active_only)
    ]


@router.get("/usage", response_model=list[UsageRecordResponse])
async def list_usage(
    request: Request,
    user_id: str | None = None,
    api_key_id: str | None = None,
    provider: str | None = None,
    outcome: str | None = None,
    limit: int = 100,
) -> list[UsageRecordResponse]:
    usage_service = request.app.state.usage_service
    return [
        UsageRecordResponse(
            id=u.id,
            request_id=u.request_id,
            user_id=u.user_id,
            api_key_id=u.api_key_id,
            provider=u.provider,
            model_id=u.model_id,
            pricing_version_id=u.pricing_version_id,
            reservation_id=u.reservation_id,
            outcome=u.outcome,
            billing_certainty=u.billing_certainty,
            estimated_input_tokens=u.estimated_input_tokens,
            estimated_output_tokens=u.estimated_output_tokens,
            estimated_cost_micro_usd=u.estimated_cost_micro_usd,
            reserved_cost_micro_usd=u.reserved_cost_micro_usd,
            reported_prompt_tokens=u.reported_prompt_tokens,
            reported_completion_tokens=u.reported_completion_tokens,
            reported_total_tokens=u.reported_total_tokens,
            reconciled_cost_micro_usd=u.reconciled_cost_micro_usd,
            latency_ms=u.latency_ms,
            attempts_count=u.attempts_count,
            routing_decision=u.routing_decision,
            created_at=u.created_at,
        )
        for u in usage_service.list_usage(
            user_id=user_id,
            api_key_id=api_key_id,
            provider=provider,
            outcome=outcome,
            limit=limit,
        )
    ]


class CreateBudgetRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    scope: BudgetScope
    scope_id: str | None = None
    period: BudgetPeriod
    limit_micro_usd: int = Field(ge=0)
    currency: str = "USD"
    reset_timezone: str = "UTC"


class BudgetPolicyResponse(BaseModel):
    id: str
    name: str
    scope: str
    scope_id: str | None
    period: str
    currency: str
    reset_timezone: str
    limit_micro_usd: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class BudgetStatusResponse(BaseModel):
    budget: BudgetPolicyResponse
    window_start_utc: datetime | None
    window_end_utc: datetime | None
    committed_micro_usd: int
    remaining_micro_usd: int


class ReservationResponse(BaseModel):
    id: str
    request_id: str
    idempotency_key: str
    user_id: str
    api_key_id: str
    provider: str
    model_id: str
    pricing_version_id: str
    status: str
    estimated_cost_micro_usd: int
    reserved_cost_micro_usd: int
    settled_cost_micro_usd: int | None
    effective_charged_micro_usd: int
    reason: str | None
    created_at: datetime
    settled_at: datetime | None


@router.post("/budgets", response_model=BudgetPolicyResponse, status_code=status.HTTP_201_CREATED)
async def create_budget(
    payload: CreateBudgetRequest,
    request: Request,
) -> BudgetPolicyResponse:
    b = request.app.state.budget_service.create_budget(
        name=payload.name,
        scope=payload.scope,
        scope_id=payload.scope_id,
        period=payload.period,
        limit_micro_usd=payload.limit_micro_usd,
        currency=payload.currency,
        reset_timezone=payload.reset_timezone,
        request_id=get_request_id(request),
    )
    return BudgetPolicyResponse(
        id=b.id,
        name=b.name,
        scope=b.scope,
        scope_id=b.scope_id,
        period=b.period,
        currency=b.currency,
        reset_timezone=b.reset_timezone,
        limit_micro_usd=b.limit_micro_usd,
        is_active=b.is_active,
        created_at=b.created_at,
        updated_at=b.updated_at,
    )


@router.get("/budgets", response_model=list[BudgetPolicyResponse])
async def list_budgets(
    request: Request,
    active_only: bool = True,
) -> list[BudgetPolicyResponse]:
    return [
        BudgetPolicyResponse(
            id=b.id,
            name=b.name,
            scope=b.scope,
            scope_id=b.scope_id,
            period=b.period,
            currency=b.currency,
            reset_timezone=b.reset_timezone,
            limit_micro_usd=b.limit_micro_usd,
            is_active=b.is_active,
            created_at=b.created_at,
            updated_at=b.updated_at,
        )
        for b in request.app.state.budget_service.list_budgets(active_only=active_only)
    ]


@router.get("/budgets/{budget_id}/status", response_model=BudgetStatusResponse)
async def get_budget_status(budget_id: str, request: Request) -> BudgetStatusResponse:
    st = request.app.state.budget_service.get_budget_status(budget_id)
    b = st.budget
    return BudgetStatusResponse(
        budget=BudgetPolicyResponse(
            id=b.id,
            name=b.name,
            scope=b.scope,
            scope_id=b.scope_id,
            period=b.period,
            currency=b.currency,
            reset_timezone=b.reset_timezone,
            limit_micro_usd=b.limit_micro_usd,
            is_active=b.is_active,
            created_at=b.created_at,
            updated_at=b.updated_at,
        ),
        window_start_utc=st.window_start_utc,
        window_end_utc=st.window_end_utc,
        committed_micro_usd=st.committed_micro_usd,
        remaining_micro_usd=st.remaining_micro_usd,
    )


@router.get("/reservations", response_model=list[ReservationResponse])
async def list_reservations(
    request: Request,
    status_filter: str | None = None,
    api_key_id: str | None = None,
    limit: int = 100,
) -> list[ReservationResponse]:
    return [
        ReservationResponse(
            id=r.id,
            request_id=r.request_id,
            idempotency_key=r.idempotency_key,
            user_id=r.user_id,
            api_key_id=r.api_key_id,
            provider=r.provider,
            model_id=r.model_id,
            pricing_version_id=r.pricing_version_id,
            status=r.status,
            estimated_cost_micro_usd=r.estimated_cost_micro_usd,
            reserved_cost_micro_usd=r.reserved_cost_micro_usd,
            settled_cost_micro_usd=r.settled_cost_micro_usd,
            effective_charged_micro_usd=r.effective_charged_micro_usd,
            reason=r.reason,
            created_at=r.created_at,
            settled_at=r.settled_at,
        )
        for r in request.app.state.budget_service.list_reservations(
            status=status_filter,
            api_key_id=api_key_id,
            limit=limit,
        )
    ]


class RouteTargetPayload(BaseModel):
    provider: str = Field(min_length=2, max_length=64)
    model_id: str = Field(min_length=1, max_length=128)


class UpsertRoutingPolicyRequest(BaseModel):
    alias: str = Field(min_length=1, max_length=128)
    targets: list[RouteTargetPayload] = Field(min_length=1, max_length=5)
    max_retries_per_target: int = Field(default=1, ge=0, le=3)
    allow_fallback: bool = True
    allow_cost_increase_on_fallback: bool = False
    timeout_seconds: int | None = Field(default=None, ge=1, le=300)


class RoutingPolicyResponse(BaseModel):
    id: str
    alias: str
    targets: list[RouteTargetPayload]
    max_retries_per_target: int
    allow_fallback: bool
    allow_cost_increase_on_fallback: bool
    timeout_seconds: int | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


@router.post(
    "/routing-policies",
    response_model=RoutingPolicyResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upsert_routing_policy(
    payload: UpsertRoutingPolicyRequest,
    request: Request,
) -> RoutingPolicyResponse:
    from sentinel.modules.routing import RouteTarget

    view = request.app.state.routing_service.upsert_policy(
        alias=payload.alias,
        targets=[RouteTarget(provider=t.provider, model_id=t.model_id) for t in payload.targets],
        max_retries_per_target=payload.max_retries_per_target,
        allow_fallback=payload.allow_fallback,
        allow_cost_increase_on_fallback=payload.allow_cost_increase_on_fallback,
        timeout_seconds=payload.timeout_seconds,
        request_id=get_request_id(request),
    )
    return RoutingPolicyResponse(
        id=view.id,
        alias=view.alias,
        targets=[
            RouteTargetPayload(provider=t.provider, model_id=t.model_id) for t in view.targets
        ],
        max_retries_per_target=view.max_retries_per_target,
        allow_fallback=view.allow_fallback,
        allow_cost_increase_on_fallback=view.allow_cost_increase_on_fallback,
        timeout_seconds=view.timeout_seconds,
        is_active=view.is_active,
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


@router.get("/routing-policies", response_model=list[RoutingPolicyResponse])
async def list_routing_policies(
    request: Request,
    active_only: bool = True,
) -> list[RoutingPolicyResponse]:
    return [
        RoutingPolicyResponse(
            id=v.id,
            alias=v.alias,
            targets=[
                RouteTargetPayload(provider=t.provider, model_id=t.model_id) for t in v.targets
            ],
            max_retries_per_target=v.max_retries_per_target,
            allow_fallback=v.allow_fallback,
            allow_cost_increase_on_fallback=v.allow_cost_increase_on_fallback,
            timeout_seconds=v.timeout_seconds,
            is_active=v.is_active,
            created_at=v.created_at,
            updated_at=v.updated_at,
        )
        for v in request.app.state.routing_service.list_policies(active_only=active_only)
    ]


@router.get("/providers")
async def list_providers(request: Request) -> list[dict[str, Any]]:
    registry = request.app.state.provider_registry
    return [
        {
            "provider": str(st.provider),
            "provider_type": st.provider_type,
            "configured": st.configured,
            "enabled": st.enabled,
            "detail": st.detail,
        }
        for st in registry.health_summary()
    ]


@router.get("/metrics")
async def get_metrics_json(request: Request) -> dict[str, Any]:
    """Return real operational gateway metrics snapshot (admin-protected)."""
    return request.app.state.metrics.snapshot()


@router.get("/metrics/prometheus")
async def get_metrics_prometheus(request: Request) -> Any:
    """Return Prometheus text exposition metrics backed by real instrumentation."""
    from fastapi.responses import PlainTextResponse

    return PlainTextResponse(
        content=request.app.state.metrics.render_prometheus(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


class UpsertCustomProviderRequest(BaseModel):
    provider_id: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=8, max_length=512)
    default_model: str = Field(min_length=1, max_length=128)
    models: list[str] | None = None
    custom_headers: dict[str, str] = Field(default_factory=dict)
    attribution: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    requires_api_key: bool = True
    allow_insecure_http: bool = False
    allow_private_network: bool = False
    enabled: bool = True
    supports_streaming: bool = True
    supports_usage_reporting: bool = True
    supports_model_discovery: bool = True
    supports_tools: bool = False
    supports_structured_output: bool = False
    max_context_tokens: int = Field(default=128_000, ge=256, le=2_000_000)
    max_output_tokens: int = Field(default=8_192, ge=1, le=131_072)


class CustomProviderResponse(BaseModel):
    id: str
    provider_id: str
    display_name: str
    base_url: str
    default_model: str
    models: list[str]
    custom_headers: dict[str, str]
    attribution: dict[str, str]
    timeout_seconds: int
    requires_api_key: bool
    allow_insecure_http: bool
    allow_private_network: bool
    enabled: bool
    supports_streaming: bool
    supports_usage_reporting: bool
    supports_model_discovery: bool
    supports_tools: bool
    supports_structured_output: bool
    created_at: datetime
    updated_at: datetime


@router.post(
    "/custom-providers",
    response_model=CustomProviderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upsert_custom_provider(
    payload: UpsertCustomProviderRequest,
    request: Request,
) -> CustomProviderResponse:
    """Register or update a custom OpenAI-compatible provider with strict SSRF checks."""
    svc = request.app.state.custom_provider_service
    view = svc.upsert_provider(
        provider_id=payload.provider_id,
        display_name=payload.display_name,
        base_url=payload.base_url,
        default_model=payload.default_model,
        models=payload.models,
        custom_headers=payload.custom_headers,
        attribution=payload.attribution,
        timeout_seconds=payload.timeout_seconds,
        requires_api_key=payload.requires_api_key,
        allow_insecure_http=payload.allow_insecure_http,
        allow_private_network=payload.allow_private_network,
        enabled=payload.enabled,
        supports_streaming=payload.supports_streaming,
        supports_usage_reporting=payload.supports_usage_reporting,
        supports_model_discovery=payload.supports_model_discovery,
        supports_tools=payload.supports_tools,
        supports_structured_output=payload.supports_structured_output,
        max_context_tokens=payload.max_context_tokens,
        max_output_tokens=payload.max_output_tokens,
        request_id=get_request_id(request),
    )
    return CustomProviderResponse(
        id=view.id,
        provider_id=view.provider_id,
        display_name=view.display_name,
        base_url=view.base_url,
        default_model=view.default_model,
        models=view.models,
        custom_headers=view.custom_headers,
        attribution=view.attribution,
        timeout_seconds=view.timeout_seconds,
        requires_api_key=view.requires_api_key,
        allow_insecure_http=view.allow_insecure_http,
        allow_private_network=view.allow_private_network,
        enabled=view.enabled,
        supports_streaming=view.supports_streaming,
        supports_usage_reporting=view.supports_usage_reporting,
        supports_model_discovery=view.supports_model_discovery,
        supports_tools=view.supports_tools,
        supports_structured_output=view.supports_structured_output,
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


@router.get("/custom-providers", response_model=list[CustomProviderResponse])
async def list_custom_providers(request: Request) -> list[CustomProviderResponse]:
    svc = request.app.state.custom_provider_service
    return [
        CustomProviderResponse(
            id=v.id,
            provider_id=v.provider_id,
            display_name=v.display_name,
            base_url=v.base_url,
            default_model=v.default_model,
            models=v.models,
            custom_headers=v.custom_headers,
            attribution=v.attribution,
            timeout_seconds=v.timeout_seconds,
            requires_api_key=v.requires_api_key,
            allow_insecure_http=v.allow_insecure_http,
            allow_private_network=v.allow_private_network,
            enabled=v.enabled,
            supports_streaming=v.supports_streaming,
            supports_usage_reporting=v.supports_usage_reporting,
            supports_model_discovery=v.supports_model_discovery,
            supports_tools=v.supports_tools,
            supports_structured_output=v.supports_structured_output,
            created_at=v.created_at,
            updated_at=v.updated_at,
        )
        for v in svc.list_providers()
    ]


@router.delete("/custom-providers/{provider_id}")
async def delete_custom_provider(provider_id: str, request: Request) -> dict[str, str]:
    svc = request.app.state.custom_provider_service
    svc.delete_provider(provider_id, request_id=get_request_id(request))
    return {"status": "deleted", "provider_id": provider_id}


@router.post("/providers/{provider_id}/discover-models")
async def discover_provider_models(provider_id: str, request: Request) -> dict[str, Any]:
    """Run live model discovery against a registered provider adapter that supports it."""
    from sentinel.core.exceptions import CapabilityUnsupportedError
    from sentinel.core.interfaces.providers import SupportsModelDiscovery

    registry = request.app.state.provider_registry
    adapter = registry.get(provider_id)
    if not isinstance(adapter, SupportsModelDiscovery):
        raise CapabilityUnsupportedError(
            f"Provider '{provider_id}' does not support live model discovery"
        )
    requires_key = bool(getattr(adapter, "requires_api_key", True))
    creds = request.app.state.credential_resolver.resolve(provider_id, required=requires_key)
    models = await adapter.discover_models(creds, timeout_seconds=15.0)
    return {"provider": provider_id, "models": models, "count": len(models)}
