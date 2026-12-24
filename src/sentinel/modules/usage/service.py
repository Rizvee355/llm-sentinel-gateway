"""Versioned pricing management, conservative cost preflight, and usage ledger reconciliation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sentinel.core.exceptions import PricingUnavailableError, ValidationError
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import (
    TokenUsage,
    UsageOutcome,
    compute_cost_micro_usd,
    validate_provider_key,
)
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.database.models import PricingVersionModel, UsageRecordModel
from sentinel.infrastructure.logging import redact_value
from sentinel.modules.audit import AuditService


@dataclass(frozen=True, slots=True)
class PricingVersionView:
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


@dataclass(frozen=True, slots=True)
class CostEstimate:
    pricing_version_id: str
    pricing_version: int
    currency: str
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_cost_micro_usd: int


@dataclass(frozen=True, slots=True)
class ReconciledCost:
    pricing_version_id: str
    reconciled_cost_micro_usd: int | None
    billing_certainty: str  # "reconciled" | "unknown"
    reported_prompt_tokens: int | None
    reported_completion_tokens: int | None
    reported_total_tokens: int | None


@dataclass(frozen=True, slots=True)
class UsageRecordView:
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


def estimate_input_tokens(
    messages: tuple[ChatMessage, ...],
    *,
    tools: list[dict[str, Any]] | None = None,
) -> int:
    """Conservative upper-bound token estimate prior to provider dispatch.

    Uses a deterministic worst-case character heuristic (~3 chars/token + per-message
    framing overhead) because gateway pre-flight cannot invoke provider-specific
    tokenizers for every model without adding network latency or billable calls.
    Includes serialized tool definitions and tool-call history so tool-heavy
    requests cannot under-reserve budget.
    """
    total_chars = 0
    for m in messages:
        total_chars += len(m.content) + len(m.role) + len(m.name or "") + len(m.tool_call_id or "")
        if m.tool_calls:
            total_chars += len(json.dumps(m.tool_calls, separators=(",", ":")))
    if tools:
        total_chars += len(json.dumps(tools, separators=(",", ":")))
    return max(1, (total_chars + 2) // 3) + (16 * len(messages)) + 32


class UsageAndPricingService:
    """Manage versioned pricing snapshots, cost estimation, reconciliation, and usage records."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self._db = db
        self._audit = audit

    def register_pricing(
        self,
        *,
        provider: str,
        model_id: str,
        input_price_per_million_micro_usd: int,
        output_price_per_million_micro_usd: int,
        source: str,
        currency: str = "USD",
        request_id: str | None = None,
    ) -> PricingVersionView:
        provider_key = validate_provider_key(str(provider))
        if currency != "USD":
            raise ValidationError("Only 'USD' currency is currently supported")
        if input_price_per_million_micro_usd < 0 or output_price_per_million_micro_usd < 0:
            raise ValidationError("Pricing rates must be non-negative integer micro-USD")
        if not source.strip():
            raise ValidationError("Pricing provenance source must be provided")

        now = datetime.now(UTC)
        with self._db.immediate_transaction() as session:
            # Deactivate previous active version while keeping historical record immutable
            prior_active = session.scalars(
                select(PricingVersionModel).where(
                    PricingVersionModel.provider == provider_key,
                    PricingVersionModel.model_id == model_id,
                    PricingVersionModel.is_active.is_(True),
                )
            ).all()
            for prior in prior_active:
                prior.is_active = False
                prior.effective_to = now

            max_ver = session.scalar(
                select(func.max(PricingVersionModel.version)).where(
                    PricingVersionModel.provider == provider_key,
                    PricingVersionModel.model_id == model_id,
                )
            )
            next_version = (max_ver or 0) + 1

            record = PricingVersionModel(
                provider=provider_key,
                model_id=model_id,
                version=next_version,
                currency=currency,
                unit="per_1m_tokens",
                input_price_per_million_micro_usd=input_price_per_million_micro_usd,
                output_price_per_million_micro_usd=output_price_per_million_micro_usd,
                source=source.strip(),
                effective_from=now,
                effective_to=None,
                is_active=True,
            )
            session.add(record)
            session.flush()

            self._audit.record(
                event_type="pricing.version.created",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="pricing_version",
                resource_id=record.id,
                metadata={
                    "provider": provider_key,
                    "model_id": model_id,
                    "version": next_version,
                    "input_price_per_million_micro_usd": input_price_per_million_micro_usd,
                    "output_price_per_million_micro_usd": output_price_per_million_micro_usd,
                    "source": source.strip(),
                },
                session=session,
            )
            return self._to_pricing_view(record)

    def get_active_pricing(
        self,
        provider: str,
        model_id: str,
        *,
        session: Session | None = None,
    ) -> PricingVersionView:
        """Return active pricing snapshot or fail closed with PricingUnavailableError."""
        provider_key = validate_provider_key(str(provider))

        def _query(sess: Session) -> PricingVersionView:
            row = sess.scalar(
                select(PricingVersionModel)
                .where(
                    PricingVersionModel.provider == provider_key,
                    PricingVersionModel.model_id == model_id,
                    PricingVersionModel.is_active.is_(True),
                )
                .order_by(PricingVersionModel.version.desc())
                .limit(1)
            )
            if row is None:
                raise PricingUnavailableError(
                    f"No active pricing version configured for {provider_key}:{model_id}. "
                    "Unknown pricing is never treated as zero."
                )
            return self._to_pricing_view(row)

        if session is not None:
            return _query(session)
        with self._db.session() as own_session:
            return _query(own_session)

    def list_pricing(
        self,
        *,
        provider: str | None = None,
        active_only: bool = True,
    ) -> list[PricingVersionView]:
        with self._db.session() as session:
            stmt = select(PricingVersionModel).order_by(
                PricingVersionModel.provider.asc(),
                PricingVersionModel.model_id.asc(),
                PricingVersionModel.version.desc(),
            )
            if provider is not None:
                provider_key = validate_provider_key(str(provider))
                stmt = stmt.where(PricingVersionModel.provider == provider_key)
            if active_only:
                stmt = stmt.where(PricingVersionModel.is_active.is_(True))
            return [self._to_pricing_view(r) for r in session.scalars(stmt).all()]

    def estimate_request_cost(
        self,
        *,
        provider: str,
        request: NormalizedChatRequest,
    ) -> CostEstimate:
        """Compute upper-bound pre-dispatch cost estimate from active versioned pricing."""
        pricing = self.get_active_pricing(provider, request.model)
        est_input = estimate_input_tokens(request.messages, tools=request.tools)
        est_output = request.max_tokens
        est_cost = compute_cost_micro_usd(
            input_tokens=est_input,
            output_tokens=est_output,
            input_price_per_million_micro_usd=pricing.input_price_per_million_micro_usd,
            output_price_per_million_micro_usd=pricing.output_price_per_million_micro_usd,
        )
        return CostEstimate(
            pricing_version_id=pricing.id,
            pricing_version=pricing.version,
            currency=pricing.currency,
            estimated_input_tokens=est_input,
            estimated_output_tokens=est_output,
            estimated_cost_micro_usd=est_cost,
        )

    def reconcile_usage(
        self,
        *,
        pricing_version_id: str,
        usage: TokenUsage | None,
        session: Session | None = None,
    ) -> ReconciledCost:
        """Reconcile provider-reported usage against the exact pricing version locked at admission.

        If provider usage is missing or malformed, returns ``billing_certainty='unknown'``
        and ``reconciled_cost_micro_usd=None`` rather than coercing to zero.
        """
        if (
            usage is None
            or not usage.is_complete
            or usage.prompt_tokens is None
            or usage.completion_tokens is None
        ):
            return ReconciledCost(
                pricing_version_id=pricing_version_id,
                reconciled_cost_micro_usd=None,
                billing_certainty="unknown",
                reported_prompt_tokens=usage.prompt_tokens if usage else None,
                reported_completion_tokens=usage.completion_tokens if usage else None,
                reported_total_tokens=usage.total_tokens if usage else None,
            )

        prompt_tokens = usage.prompt_tokens
        completion_tokens = usage.completion_tokens
        total_tokens = (
            usage.total_tokens
            if usage.total_tokens is not None
            else prompt_tokens + completion_tokens
        )

        def _compute(sess: Session) -> ReconciledCost:
            pricing = sess.get(PricingVersionModel, pricing_version_id)
            if pricing is None:
                raise PricingUnavailableError(
                    f"Locked pricing version '{pricing_version_id}' not found for reconciliation"
                )
            cost = compute_cost_micro_usd(
                input_tokens=prompt_tokens,
                output_tokens=completion_tokens,
                input_price_per_million_micro_usd=pricing.input_price_per_million_micro_usd,
                output_price_per_million_micro_usd=pricing.output_price_per_million_micro_usd,
            )
            return ReconciledCost(
                pricing_version_id=pricing_version_id,
                reconciled_cost_micro_usd=cost,
                billing_certainty="reconciled",
                reported_prompt_tokens=prompt_tokens,
                reported_completion_tokens=completion_tokens,
                reported_total_tokens=total_tokens,
            )

        if session is not None:
            return _compute(session)
        with self._db.session() as own_session:
            return _compute(own_session)

    def record_usage(
        self,
        *,
        request_id: str,
        user_id: str,
        api_key_id: str,
        provider: str,
        model_id: str,
        outcome: UsageOutcome,
        billing_certainty: str,
        pricing_version_id: str | None = None,
        reservation_id: str | None = None,
        idempotency_key: str | None = None,
        estimated_input_tokens: int = 0,
        estimated_output_tokens: int = 0,
        estimated_cost_micro_usd: int = 0,
        reserved_cost_micro_usd: int = 0,
        reported_prompt_tokens: int | None = None,
        reported_completion_tokens: int | None = None,
        reported_total_tokens: int | None = None,
        reconciled_cost_micro_usd: int | None = None,
        latency_ms: int | None = None,
        attempts_count: int = 0,
        routing_decision: dict[str, Any] | None = None,
        session: Session | None = None,
    ) -> UsageRecordView:
        sanitized_routing = redact_value(routing_decision or {}, redact_prompts=True)

        def _insert(sess: Session) -> UsageRecordView:
            if idempotency_key is not None:
                existing = sess.scalar(
                    select(UsageRecordModel).where(
                        UsageRecordModel.idempotency_key == idempotency_key
                    )
                )
                if existing is not None:
                    return self._to_usage_view(existing)

            row = UsageRecordModel(
                request_id=request_id,
                idempotency_key=idempotency_key,
                user_id=user_id,
                api_key_id=api_key_id,
                provider=provider,
                model_id=model_id,
                pricing_version_id=pricing_version_id,
                reservation_id=reservation_id,
                outcome=outcome.value,
                billing_certainty=billing_certainty,
                estimated_input_tokens=estimated_input_tokens,
                estimated_output_tokens=estimated_output_tokens,
                estimated_cost_micro_usd=estimated_cost_micro_usd,
                reserved_cost_micro_usd=reserved_cost_micro_usd,
                reported_prompt_tokens=reported_prompt_tokens,
                reported_completion_tokens=reported_completion_tokens,
                reported_total_tokens=reported_total_tokens,
                reconciled_cost_micro_usd=reconciled_cost_micro_usd,
                latency_ms=latency_ms,
                attempts_count=attempts_count,
                routing_decision_json=json.dumps(sanitized_routing, sort_keys=True, default=str),
            )
            sess.add(row)
            sess.flush()
            return self._to_usage_view(row)

        if session is not None:
            return _insert(session)
        with self._db.immediate_transaction() as own_session:
            return _insert(own_session)

    def list_usage(
        self,
        *,
        user_id: str | None = None,
        api_key_id: str | None = None,
        provider: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> list[UsageRecordView]:
        bounded = max(1, min(limit, 500))
        with self._db.session() as session:
            stmt = select(UsageRecordModel).order_by(UsageRecordModel.created_at.desc())
            if user_id:
                stmt = stmt.where(UsageRecordModel.user_id == user_id)
            if api_key_id:
                stmt = stmt.where(UsageRecordModel.api_key_id == api_key_id)
            if provider:
                stmt = stmt.where(UsageRecordModel.provider == provider)
            if outcome:
                stmt = stmt.where(UsageRecordModel.outcome == outcome)
            stmt = stmt.limit(bounded)
            return [self._to_usage_view(r) for r in session.scalars(stmt).all()]

    @staticmethod
    def _to_pricing_view(row: PricingVersionModel) -> PricingVersionView:
        return PricingVersionView(
            id=row.id,
            provider=row.provider,
            model_id=row.model_id,
            version=row.version,
            currency=row.currency,
            unit=row.unit,
            input_price_per_million_micro_usd=row.input_price_per_million_micro_usd,
            output_price_per_million_micro_usd=row.output_price_per_million_micro_usd,
            source=row.source,
            effective_from=row.effective_from,
            effective_to=row.effective_to,
            is_active=row.is_active,
            created_at=row.created_at,
        )

    @staticmethod
    def _to_usage_view(row: UsageRecordModel) -> UsageRecordView:
        return UsageRecordView(
            id=row.id,
            request_id=row.request_id,
            user_id=row.user_id,
            api_key_id=row.api_key_id,
            provider=row.provider,
            model_id=row.model_id,
            pricing_version_id=row.pricing_version_id,
            reservation_id=row.reservation_id,
            outcome=row.outcome,
            billing_certainty=row.billing_certainty,
            estimated_input_tokens=row.estimated_input_tokens,
            estimated_output_tokens=row.estimated_output_tokens,
            estimated_cost_micro_usd=row.estimated_cost_micro_usd,
            reserved_cost_micro_usd=row.reserved_cost_micro_usd,
            reported_prompt_tokens=row.reported_prompt_tokens,
            reported_completion_tokens=row.reported_completion_tokens,
            reported_total_tokens=row.reported_total_tokens,
            reconciled_cost_micro_usd=row.reconciled_cost_micro_usd,
            latency_ms=row.latency_ms,
            attempts_count=row.attempts_count,
            routing_decision=json.loads(row.routing_decision_json),
            created_at=row.created_at,
        )
