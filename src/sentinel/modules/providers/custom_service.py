"""Persistence and live registry management for custom OpenAI-compatible providers."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import inspect, select

from sentinel.config import Settings
from sentinel.core.exceptions import ConflictError, NotFoundError, ValidationError
from sentinel.core.models import (
    BUILTIN_PROVIDER_IDS,
    ModelCapabilities,
    validate_provider_key,
)
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.database.models import CustomProviderModel
from sentinel.modules.audit import AuditService
from sentinel.modules.providers.custom import CustomOpenAICompatibleAdapter, CustomProviderConfig
from sentinel.modules.providers.registry import ProviderRegistry
from sentinel.modules.providers.ssrf import (
    CustomEndpointPolicy,
    resolve_and_validate_custom_endpoint,
    validate_custom_headers,
)


@dataclass(frozen=True, slots=True)
class CustomProviderView:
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


class CustomProviderService:
    """Persist, SSRF-validate, and dynamically register custom OpenAI-compatible providers."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        registry: ProviderRegistry,
        audit: AuditService,
        *,
        resolver_fn: Callable[..., list[Any]] | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._registry = registry
        self._audit = audit
        self._resolver_fn = resolver_fn
        self._endpoint_policy = CustomEndpointPolicy.from_raw(
            allow_local_http_providers=settings.allow_local_http_providers,
            trusted_local_hosts=settings.trusted_local_provider_hosts,
            trusted_private_cidrs=settings.trusted_private_provider_cidrs,
        )

    @property
    def endpoint_policy(self) -> CustomEndpointPolicy:
        return self._endpoint_policy

    def load_into_registry(self) -> int:
        """Load persisted custom providers into the live ProviderRegistry at startup."""
        insp = inspect(self._db.engine)
        if not insp.has_table("custom_providers"):
            return 0
        loaded = 0
        with self._db.session() as session:
            rows = session.scalars(select(CustomProviderModel)).all()
            for row in rows:
                adapter = self._build_adapter(row)
                if row.enabled:
                    self._registry.register(adapter)
                    loaded += 1
        return loaded

    def upsert_provider(
        self,
        *,
        provider_id: str,
        display_name: str,
        base_url: str,
        default_model: str,
        models: list[str] | None = None,
        custom_headers: dict[str, str] | None = None,
        attribution: dict[str, str] | None = None,
        timeout_seconds: int = 30,
        requires_api_key: bool = True,
        allow_insecure_http: bool = False,
        allow_private_network: bool = False,
        enabled: bool = True,
        supports_streaming: bool = True,
        supports_usage_reporting: bool = True,
        supports_model_discovery: bool = True,
        supports_tools: bool = False,
        supports_structured_output: bool = False,
        max_context_tokens: int = 128_000,
        max_output_tokens: int = 8_192,
        request_id: str | None = None,
    ) -> CustomProviderView:
        key = validate_provider_key(provider_id)
        if key in BUILTIN_PROVIDER_IDS:
            raise ConflictError(f"Provider ID '{key}' is reserved for a built-in provider adapter")
        if not display_name.strip():
            raise ValidationError("display_name cannot be empty")
        if not default_model.strip():
            raise ValidationError("default_model cannot be empty")
        if not (1 <= timeout_seconds <= 300):
            raise ValidationError("timeout_seconds must be between 1 and 300")

        # Validate SSRF policy & custom headers strictly at configuration time
        resolve_and_validate_custom_endpoint(
            base_url,
            policy=self._endpoint_policy,
            allow_insecure_http=allow_insecure_http,
            allow_private_network=allow_private_network,
            resolver_fn=self._resolver_fn,
        )
        cleaned_headers = validate_custom_headers(custom_headers)

        clean_attr: dict[str, str] = {}
        for attr_key in ("site_url", "app_name"):
            if attribution and attribution.get(attr_key):
                clean_attr[attr_key] = str(attribution[attr_key]).strip()
        if clean_attr:
            validate_custom_headers(
                {
                    **(
                        {"HTTP-Referer": clean_attr["site_url"]} if "site_url" in clean_attr else {}
                    ),
                    **({"X-Title": clean_attr["app_name"]} if "app_name" in clean_attr else {}),
                }
            )

        model_ids = [m.strip() for m in (models or [default_model]) if m.strip()]
        if default_model.strip() not in model_ids:
            model_ids.insert(0, default_model.strip())
        # Deduplicate while preserving deterministic order
        unique_models = list(dict.fromkeys(model_ids))
        model_defs = [
            {
                "model_id": mid,
                "max_context_tokens": max_context_tokens,
                "max_output_tokens": max_output_tokens,
            }
            for mid in unique_models
        ]

        with self._db.session() as session:
            existing = session.scalar(
                select(CustomProviderModel).where(CustomProviderModel.provider_id == key)
            )
            if existing is None:
                record = CustomProviderModel(
                    provider_id=key,
                    display_name=display_name.strip(),
                    base_url=base_url.strip().rstrip("/"),
                    default_model=default_model.strip(),
                    models_json=json.dumps(model_defs),
                    custom_headers_json=json.dumps(cleaned_headers),
                    attribution_json=json.dumps(clean_attr),
                    timeout_seconds=timeout_seconds,
                    requires_api_key=requires_api_key,
                    allow_insecure_http=allow_insecure_http,
                    allow_private_network=allow_private_network,
                    enabled=enabled,
                    supports_streaming=supports_streaming,
                    supports_usage_reporting=supports_usage_reporting,
                    supports_model_discovery=supports_model_discovery,
                    supports_tools=supports_tools,
                    supports_structured_output=supports_structured_output,
                )
                session.add(record)
                session.flush()
            else:
                record = existing
                record.display_name = display_name.strip()
                record.base_url = base_url.strip().rstrip("/")
                record.default_model = default_model.strip()
                record.models_json = json.dumps(model_defs)
                record.custom_headers_json = json.dumps(cleaned_headers)
                record.attribution_json = json.dumps(clean_attr)
                record.timeout_seconds = timeout_seconds
                record.requires_api_key = requires_api_key
                record.allow_insecure_http = allow_insecure_http
                record.allow_private_network = allow_private_network
                record.enabled = enabled
                record.supports_streaming = supports_streaming
                record.supports_usage_reporting = supports_usage_reporting
                record.supports_model_discovery = supports_model_discovery
                record.supports_tools = supports_tools
                record.supports_structured_output = supports_structured_output
                session.flush()

            self._audit.record(
                event_type="custom_provider.upserted",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="custom_provider",
                resource_id=record.id,
                metadata={
                    "provider_id": key,
                    "display_name": record.display_name,
                    "models": unique_models,
                    "enabled": enabled,
                    "requires_api_key": requires_api_key,
                    "allow_insecure_http": allow_insecure_http,
                    "allow_private_network": allow_private_network,
                },
                session=session,
            )
            view = self._to_view(record)
            adapter = self._build_adapter(record)

        if view.enabled:
            self._registry.register(adapter)
        else:
            self._registry.unregister(key)
        return view

    def delete_provider(self, provider_id: str, *, request_id: str | None = None) -> None:
        key = validate_provider_key(provider_id)
        with self._db.session() as session:
            record = session.scalar(
                select(CustomProviderModel).where(CustomProviderModel.provider_id == key)
            )
            if record is None:
                raise NotFoundError(f"Custom provider '{key}' not found")
            rec_id = record.id
            session.delete(record)
            self._audit.record(
                event_type="custom_provider.deleted",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="custom_provider",
                resource_id=rec_id,
                metadata={"provider_id": key},
                session=session,
            )
        self._registry.unregister(key)

    def list_providers(self) -> list[CustomProviderView]:
        with self._db.session() as session:
            rows = session.scalars(
                select(CustomProviderModel).order_by(CustomProviderModel.provider_id.asc())
            ).all()
            return [self._to_view(r) for r in rows]

    def _build_adapter(self, row: CustomProviderModel) -> CustomOpenAICompatibleAdapter:
        raw_models = json.loads(row.models_json)
        model_caps = tuple(
            ModelCapabilities(
                provider=row.provider_id,
                model_id=str(m["model_id"]),
                supports_streaming=row.supports_streaming,
                supports_system_messages=True,
                supports_tools=row.supports_tools,
                supports_temperature=True,
                supports_top_p=True,
                supports_stop=True,
                supports_structured_output=row.supports_structured_output,
                supports_stream_usage=row.supports_usage_reporting,
                supports_usage_reporting=row.supports_usage_reporting,
                supports_model_discovery=row.supports_model_discovery,
                max_context_tokens=int(m.get("max_context_tokens", 128_000)),
                max_output_tokens=int(m.get("max_output_tokens", 8_192)),
            )
            for m in raw_models
        )
        cfg = CustomProviderConfig(
            provider_id=row.provider_id,
            display_name=row.display_name,
            base_url=row.base_url,
            default_model=row.default_model,
            models=model_caps,
            custom_headers=json.loads(row.custom_headers_json),
            attribution=json.loads(row.attribution_json),
            timeout_seconds=float(row.timeout_seconds),
            requires_api_key=row.requires_api_key,
            allow_insecure_http=row.allow_insecure_http,
            allow_private_network=row.allow_private_network,
            enabled=row.enabled,
            supports_streaming=row.supports_streaming,
            supports_usage_reporting=row.supports_usage_reporting,
            supports_model_discovery=row.supports_model_discovery,
            supports_tools=row.supports_tools,
            supports_structured_output=row.supports_structured_output,
        )
        return CustomOpenAICompatibleAdapter(
            cfg,
            endpoint_policy=self._endpoint_policy,
            resolver_fn=self._resolver_fn,
        )

    @staticmethod
    def _to_view(row: CustomProviderModel) -> CustomProviderView:
        raw_models = json.loads(row.models_json)
        return CustomProviderView(
            id=row.id,
            provider_id=row.provider_id,
            display_name=row.display_name,
            base_url=row.base_url,
            default_model=row.default_model,
            models=[str(m["model_id"]) for m in raw_models],
            custom_headers=json.loads(row.custom_headers_json),
            attribution=json.loads(row.attribution_json),
            timeout_seconds=row.timeout_seconds,
            requires_api_key=row.requires_api_key,
            allow_insecure_http=row.allow_insecure_http,
            allow_private_network=row.allow_private_network,
            enabled=row.enabled,
            supports_streaming=row.supports_streaming,
            supports_usage_reporting=row.supports_usage_reporting,
            supports_model_discovery=row.supports_model_discovery,
            supports_tools=row.supports_tools,
            supports_structured_output=row.supports_structured_output,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
