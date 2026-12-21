"""Deterministic routing policy registry and target resolution."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from sentinel.core.exceptions import NotFoundError, ValidationError
from sentinel.core.models import validate_provider_key
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.database.models import RoutingPolicyModel
from sentinel.modules.audit import AuditService
from sentinel.modules.providers import ProviderRegistry


@dataclass(frozen=True, slots=True)
class RouteTarget:
    provider: str
    model_id: str


@dataclass(frozen=True, slots=True)
class RoutingPolicyView:
    id: str
    alias: str
    targets: tuple[RouteTarget, ...]
    max_retries_per_target: int
    allow_fallback: bool
    allow_cost_increase_on_fallback: bool
    timeout_seconds: int | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ResolvedRoutePlan:
    requested_model: str
    policy_alias: str | None
    targets: tuple[RouteTarget, ...]
    max_retries_per_target: int
    allow_fallback: bool
    allow_cost_increase_on_fallback: bool
    timeout_seconds: float | None


class RoutingService:
    """Manage deterministic routing policies and resolve requested models into ordered plans."""

    def __init__(
        self,
        db: DatabaseManager,
        registry: ProviderRegistry,
        audit: AuditService,
    ) -> None:
        self._db = db
        self._registry = registry
        self._audit = audit

    def upsert_policy(
        self,
        *,
        alias: str,
        targets: list[RouteTarget],
        max_retries_per_target: int = 1,
        allow_fallback: bool = True,
        allow_cost_increase_on_fallback: bool = False,
        timeout_seconds: int | None = None,
        request_id: str | None = None,
    ) -> RoutingPolicyView:
        if not alias.strip():
            raise ValidationError("Routing policy alias cannot be empty")
        if not targets:
            raise ValidationError("Routing policy must declare at least one target")
        if not (0 <= max_retries_per_target <= 3):
            raise ValidationError("max_retries_per_target must be bounded between 0 and 3")
        if timeout_seconds is not None and not (1 <= timeout_seconds <= 300):
            raise ValidationError("timeout_seconds must be between 1 and 300 seconds")

        normalized_targets: list[RouteTarget] = []
        for target in targets:
            provider_key = validate_provider_key(str(target.provider))
            adapter = self._registry.get(provider_key)
            if adapter.get_model_metadata(target.model_id) is None:
                raise ValidationError(
                    f"Model '{target.model_id}' is not registered on provider '{provider_key}'"
                )
            normalized_targets.append(RouteTarget(provider=provider_key, model_id=target.model_id))

        serialized = json.dumps(
            [{"provider": t.provider, "model_id": t.model_id} for t in normalized_targets]
        )

        with self._db.session() as session:
            existing = session.scalar(
                select(RoutingPolicyModel).where(RoutingPolicyModel.alias == alias)
            )
            if existing is None:
                record = RoutingPolicyModel(
                    alias=alias,
                    targets_json=serialized,
                    max_retries_per_target=max_retries_per_target,
                    allow_fallback=allow_fallback,
                    allow_cost_increase_on_fallback=allow_cost_increase_on_fallback,
                    timeout_seconds=timeout_seconds,
                    is_active=True,
                )
                session.add(record)
                session.flush()
            else:
                record = existing
                record.targets_json = serialized
                record.max_retries_per_target = max_retries_per_target
                record.allow_fallback = allow_fallback
                record.allow_cost_increase_on_fallback = allow_cost_increase_on_fallback
                record.timeout_seconds = timeout_seconds
                record.is_active = True
                session.flush()

            self._audit.record(
                event_type="routing.policy.upserted",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="routing_policy",
                resource_id=record.id,
                metadata={
                    "alias": alias,
                    "targets_count": len(normalized_targets),
                    "allow_fallback": allow_fallback,
                    "allow_cost_increase_on_fallback": allow_cost_increase_on_fallback,
                    "max_retries_per_target": max_retries_per_target,
                },
                session=session,
            )
            return self._to_view(record)

    def list_policies(self, *, active_only: bool = True) -> list[RoutingPolicyView]:
        with self._db.session() as session:
            stmt = select(RoutingPolicyModel).order_by(RoutingPolicyModel.alias.asc())
            if active_only:
                stmt = stmt.where(RoutingPolicyModel.is_active.is_(True))
            return [self._to_view(r) for r in session.scalars(stmt).all()]

    def resolve_route(self, requested_model: str) -> ResolvedRoutePlan:
        """Deterministically resolve an explicit routing policy or registered provider model."""
        with self._db.session() as session:
            policy = session.scalar(
                select(RoutingPolicyModel).where(
                    RoutingPolicyModel.alias == requested_model,
                    RoutingPolicyModel.is_active.is_(True),
                )
            )
            if policy is not None:
                view = self._to_view(policy)
                return ResolvedRoutePlan(
                    requested_model=requested_model,
                    policy_alias=view.alias,
                    targets=view.targets,
                    max_retries_per_target=view.max_retries_per_target,
                    allow_fallback=view.allow_fallback,
                    allow_cost_increase_on_fallback=view.allow_cost_increase_on_fallback,
                    timeout_seconds=(
                        float(view.timeout_seconds) if view.timeout_seconds is not None else None
                    ),
                )

        # Direct model lookup (supports either bare model_id or explicit "provider:model_id")
        match = self._registry.find_provider_for_model(requested_model)
        if match is None:
            raise NotFoundError(
                f"Model or routing alias '{requested_model}' is not configured on this gateway"
            )
        provider_key, caps = match
        return ResolvedRoutePlan(
            requested_model=requested_model,
            policy_alias=None,
            targets=(RouteTarget(provider=provider_key, model_id=caps.model_id),),
            max_retries_per_target=0,
            allow_fallback=False,
            allow_cost_increase_on_fallback=False,
            timeout_seconds=None,
        )

    @staticmethod
    def _to_view(row: RoutingPolicyModel) -> RoutingPolicyView:
        raw_targets = json.loads(row.targets_json)
        targets = tuple(
            RouteTarget(provider=str(t["provider"]), model_id=str(t["model_id"]))
            for t in raw_targets
        )
        return RoutingPolicyView(
            id=row.id,
            alias=row.alias,
            targets=targets,
            max_retries_per_target=row.max_retries_per_target,
            allow_fallback=row.allow_fallback,
            allow_cost_increase_on_fallback=row.allow_cost_increase_on_fallback,
            timeout_seconds=row.timeout_seconds,
            is_active=row.is_active,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
