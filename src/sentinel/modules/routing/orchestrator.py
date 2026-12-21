"""Deterministic, policy-preserving inference orchestrator enforcing the full gateway lifecycle.

Request execution order (strictly enforced):
1. Authenticated principal & scope already verified at transport boundary
2. Single-instance per-key rate-limit & concurrency admission lease
3. Deterministic routing plan resolution
4. Per-target, per-attempt admission & execution:
   a. Model allowlist policy check (applies to every fallback target too)
   b. Provider capability validation
   c. Versioned pricing lookup & conservative upper-bound cost preflight
   d. Fallback cost-exposure ceiling check (no silent spend increase on fallback)
   e. Atomic SQLite ``BEGIN IMMEDIATE`` budget reservation BEFORE dispatch
   f. Scoped provider credential resolution
   g. Bounded-deadline provider dispatch
   h. Usage reconciliation & idempotent settlement / release / unknown-outcome hold
5. Auditable usage record & routing decision trace
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from typing import Any

from sentinel.config import Settings
from sentinel.core.exceptions import (
    BudgetExceededError,
    BudgetVerificationError,
    CapabilityUnsupportedError,
    ErrorCategory,
    PolicyDeniedError,
    PricingUnavailableError,
    ProviderError,
    SentinelError,
)
from sentinel.core.interfaces.credentials import CredentialResolver
from sentinel.core.interfaces.providers import (
    NormalizedChatRequest,
    NormalizedChatResponse,
)
from sentinel.core.models import UsageOutcome
from sentinel.infrastructure.logging import get_logger
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthenticatedPrincipal
from sentinel.modules.budgets import BudgetService
from sentinel.modules.providers import ProviderRegistry
from sentinel.modules.rate_limits import RateLimitHeaders, RateLimitService
from sentinel.modules.routing.service import RouteTarget, RoutingService
from sentinel.modules.usage import CostEstimate, UsageAndPricingService

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class GatewayChatResult:
    response: NormalizedChatResponse
    reservation_id: str
    pricing_version_id: str
    reconciled_cost_micro_usd: int | None
    billing_certainty: str
    rate_limit_headers: RateLimitHeaders
    routing_trace: dict[str, Any]


class GatewayOrchestrator:
    """Coordinate admission, atomic budgets, deterministic routing, retries, and settlement."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: ProviderRegistry,
        routing_service: RoutingService,
        credential_resolver: CredentialResolver,
        usage_service: UsageAndPricingService,
        budget_service: BudgetService,
        rate_limit_service: RateLimitService,
        audit_service: AuditService,
        retry_base_delay_seconds: float = 0.05,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._routing = routing_service
        self._credentials = credential_resolver
        self._usage = usage_service
        self._budgets = budget_service
        self._rate_limits = rate_limit_service
        self._audit = audit_service
        self._retry_base_delay_seconds = retry_base_delay_seconds

    def _check_model_policy(
        self,
        principal: AuthenticatedPrincipal,
        requested_model: str,
        target: RouteTarget,
    ) -> None:
        """Ensure API key model allowlists are respected on primary AND every fallback target."""
        if principal.allowed_models is None:
            return
        candidates = (
            requested_model,
            target.model_id,
            f"{target.provider.value}:{target.model_id}",
        )
        if not any(principal.is_model_allowed(c) for c in candidates):
            raise PolicyDeniedError(
                f"API key is not permitted to invoke target "
                f"'{target.provider.value}:{target.model_id}'",
                code="model_not_allowed",
            )

    def _check_target_capabilities(
        self,
        request: NormalizedChatRequest,
        target: RouteTarget,
    ) -> None:
        adapter = self._registry.get(target.provider)
        caps = adapter.get_model_metadata(target.model_id)
        if caps is None:
            raise CapabilityUnsupportedError(
                f"Model '{target.model_id}' is not registered on provider '{target.provider.value}'"
            )
        if request.stream and not caps.supports_streaming:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider.value}:{target.model_id}' does not support streaming"
            )
        if request.tools and not caps.supports_tools:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider.value}:{target.model_id}' does not support tools"
            )
        if request.max_tokens > caps.max_output_tokens:
            raise CapabilityUnsupportedError(
                f"max_tokens ({request.max_tokens}) exceeds model ceiling "
                f"({caps.max_output_tokens})"
            )

    async def execute_chat_completion(
        self,
        *,
        request_id: str,
        principal: AuthenticatedPrincipal,
        request: NormalizedChatRequest,
    ) -> GatewayChatResult:
        """Execute a non-streaming chat completion through the full deterministic gateway path."""
        lease = self._rate_limits.acquire(
            principal.api_key_id,
            rpm_override=principal.rate_limit_rpm,
            max_concurrency_override=principal.max_concurrency,
        )
        try:
            return await self._execute_within_lease(
                request_id=request_id,
                principal=principal,
                request=request,
                rate_limit_headers=lease.headers,
            )
        finally:
            lease.release()

    async def _execute_within_lease(
        self,
        *,
        request_id: str,
        principal: AuthenticatedPrincipal,
        request: NormalizedChatRequest,
        rate_limit_headers: RateLimitHeaders,
    ) -> GatewayChatResult:
        plan = self._routing.resolve_route(request.model)
        deadline = time.monotonic() + self._settings.max_total_request_timeout_seconds
        base_timeout = plan.timeout_seconds or self._settings.default_provider_timeout_seconds

        attempts_log: list[dict[str, Any]] = []
        primary_estimated_cost: int | None = None
        last_error: SentinelError | None = None
        total_attempts = 0

        for target_idx, target in enumerate(plan.targets):
            attempt_request = replace(request, model=target.model_id)

            # 1. Policy check on every target (fallback cannot bypass allowlists)
            try:
                self._check_model_policy(principal, request.model, target)
            except PolicyDeniedError as exc:
                self._record_denied_usage(
                    request_id=request_id,
                    principal=principal,
                    target=target,
                    outcome=UsageOutcome.POLICY_DENIED,
                    attempts_log=attempts_log,
                    reason=exc.code,
                )
                raise

            # 2. Capability check (never retry or fallback on unsupported features)
            self._check_target_capabilities(attempt_request, target)

            # 3. Active versioned pricing & conservative pre-dispatch cost estimate
            try:
                estimate: CostEstimate = self._usage.estimate_request_cost(
                    provider=target.provider,
                    request=attempt_request,
                )
            except PricingUnavailableError:
                raise

            if target_idx == 0:
                primary_estimated_cost = estimate.estimated_cost_micro_usd
            elif (
                primary_estimated_cost is not None
                and not plan.allow_cost_increase_on_fallback
                and estimate.estimated_cost_micro_usd > primary_estimated_cost
            ):
                attempts_log.append(
                    {
                        "target": f"{target.provider.value}:{target.model_id}",
                        "outcome": "skipped_cost_increase_blocked",
                        "estimated_cost_micro_usd": estimate.estimated_cost_micro_usd,
                        "primary_estimated_cost_micro_usd": primary_estimated_cost,
                    }
                )
                if last_error is not None:
                    raise last_error
                raise PolicyDeniedError(
                    "Fallback blocked because target estimated cost exceeds primary target ceiling",
                    code="fallback_cost_increase_denied",
                )

            max_attempts_here = 1 + plan.max_retries_per_target
            for attempt_idx in range(max_attempts_here):
                remaining_budget_secs = deadline - time.monotonic()
                if remaining_budget_secs <= 0.1:
                    raise ProviderError(
                        "Total gateway request deadline exceeded before next attempt",
                        provider=target.provider.value,
                        category=ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH,
                        code="gateway_deadline_exceeded",
                        retryable=False,
                        fallback_eligible=False,
                        dispatch_confirmed=False,
                    )

                total_attempts += 1
                attempt_timeout = min(base_timeout, remaining_budget_secs)

                # 4. Atomic budget reservation strictly BEFORE provider dispatch
                try:
                    reservation = self._budgets.reserve(
                        request_id=request_id,
                        idempotency_key=f"{request_id}:t{target_idx}:a{attempt_idx}",
                        user_id=principal.user_id,
                        api_key_id=principal.api_key_id,
                        provider=target.provider.value,
                        model_id=target.model_id,
                        pricing_version_id=estimate.pricing_version_id,
                        estimated_cost_micro_usd=estimate.estimated_cost_micro_usd,
                    )
                except (BudgetExceededError, BudgetVerificationError) as exc:
                    # Budget denial MUST immediately abort; NEVER trigger fallback!
                    self._record_denied_usage(
                        request_id=request_id,
                        principal=principal,
                        target=target,
                        outcome=UsageOutcome.BUDGET_DENIED,
                        attempts_log=attempts_log,
                        reason=exc.code,
                        pricing_version_id=estimate.pricing_version_id,
                        estimated_input_tokens=estimate.estimated_input_tokens,
                        estimated_output_tokens=estimate.estimated_output_tokens,
                        estimated_cost_micro_usd=estimate.estimated_cost_micro_usd,
                    )
                    raise

                # 5. Resolve credentials only for the admitted target
                try:
                    credentials = self._credentials.resolve(target.provider)
                except SentinelError as exc:
                    self._budgets.release(
                        reservation.id,
                        dispatch_confirmed=False,
                        reason=exc.code,
                    )
                    self._record_failure_usage(
                        request_id=request_id,
                        principal=principal,
                        target=target,
                        estimate=estimate,
                        reservation_id=reservation.id,
                        reserved_cost=reservation.reserved_cost_micro_usd,
                        outcome=UsageOutcome.FAILED_PRE_DISPATCH,
                        billing_certainty="none",
                        attempts_count=total_attempts,
                        attempts_log=[
                            *attempts_log,
                            {
                                "target": f"{target.provider.value}:{target.model_id}",
                                "attempt": attempt_idx + 1,
                                "outcome": exc.code,
                                "dispatch_confirmed": False,
                            },
                        ],
                    )
                    raise

                # 6. Dispatch to provider adapter
                adapter = self._registry.get(target.provider)
                try:
                    response = await adapter.generate(
                        attempt_request,
                        credentials,
                        timeout_seconds=attempt_timeout,
                    )
                except ProviderError as err:
                    last_error = err
                    attempts_log.append(
                        {
                            "target": f"{target.provider.value}:{target.model_id}",
                            "attempt": attempt_idx + 1,
                            "error_category": err.category.value,
                            "error_code": err.code,
                            "upstream_status": err.upstream_status,
                            "dispatch_confirmed": err.dispatch_confirmed,
                            "retryable": err.retryable,
                            "fallback_eligible": err.fallback_eligible,
                        }
                    )

                    # Settle reservation conservatively based on dispatch confirmation
                    if err.dispatch_confirmed:
                        self._budgets.mark_unknown_outcome(
                            reservation.id,
                            reason=f"provider_error_post_dispatch:{err.code}",
                        )
                    else:
                        self._budgets.release(
                            reservation.id,
                            dispatch_confirmed=False,
                            reason=f"provider_error_pre_dispatch:{err.code}",
                        )

                    # Decide bounded retry vs fallback vs immediate fail
                    can_retry_here = (
                        err.retryable
                        and (attempt_idx + 1) < max_attempts_here
                        and (deadline - time.monotonic()) > 0.25
                    )
                    if can_retry_here:
                        backoff = min(
                            self._retry_base_delay_seconds * (2**attempt_idx),
                            max(0.0, deadline - time.monotonic() - 0.1),
                        )
                        if backoff > 0:
                            await asyncio.sleep(backoff)
                        continue

                    can_fallback = (
                        plan.allow_fallback
                        and err.fallback_eligible
                        and (target_idx + 1) < len(plan.targets)
                        and (deadline - time.monotonic()) > 0.25
                    )
                    if can_fallback:
                        break  # Move to next deterministic target in plan.targets

                    # Terminal failure -> record usage and raise normalized ProviderError
                    self._record_failure_usage(
                        request_id=request_id,
                        principal=principal,
                        target=target,
                        estimate=estimate,
                        reservation_id=reservation.id,
                        reserved_cost=reservation.reserved_cost_micro_usd,
                        outcome=(
                            UsageOutcome.UNKNOWN_OUTCOME
                            if err.dispatch_confirmed
                            else UsageOutcome.FAILED_PRE_DISPATCH
                        ),
                        billing_certainty="unknown" if err.dispatch_confirmed else "none",
                        attempts_count=total_attempts,
                        attempts_log=attempts_log,
                    )
                    raise

                # 7. Provider succeeded -> reconcile reported usage & settle reservation
                reconciled = self._usage.reconcile_usage(
                    pricing_version_id=estimate.pricing_version_id,
                    usage=response.usage,
                )
                if (
                    reconciled.billing_certainty == "reconciled"
                    and reconciled.reconciled_cost_micro_usd is not None
                ):
                    self._budgets.settle(
                        reservation.id,
                        reconciled_cost_micro_usd=reconciled.reconciled_cost_micro_usd,
                        reason="reconciled_from_provider_usage",
                    )
                else:
                    # Missing/malformed usage metadata -> conservative unknown hold, NEVER $0!
                    self._budgets.mark_unknown_outcome(
                        reservation.id,
                        reason="missing_or_malformed_provider_usage",
                    )

                attempts_log.append(
                    {
                        "target": f"{target.provider.value}:{target.model_id}",
                        "attempt": attempt_idx + 1,
                        "outcome": "succeeded",
                        "latency_ms": response.latency_ms,
                        "billing_certainty": reconciled.billing_certainty,
                    }
                )
                routing_trace = {
                    "requested_model": request.model,
                    "policy_alias": plan.policy_alias,
                    "selected_provider": target.provider.value,
                    "selected_model": target.model_id,
                    "fallback_used": target_idx > 0,
                    "attempts": attempts_log,
                }

                self._usage.record_usage(
                    request_id=request_id,
                    idempotency_key=f"usage:{request_id}",
                    user_id=principal.user_id,
                    api_key_id=principal.api_key_id,
                    provider=target.provider.value,
                    model_id=target.model_id,
                    pricing_version_id=estimate.pricing_version_id,
                    reservation_id=reservation.id,
                    outcome=UsageOutcome.COMPLETED,
                    billing_certainty=reconciled.billing_certainty,
                    estimated_input_tokens=estimate.estimated_input_tokens,
                    estimated_output_tokens=estimate.estimated_output_tokens,
                    estimated_cost_micro_usd=estimate.estimated_cost_micro_usd,
                    reserved_cost_micro_usd=reservation.reserved_cost_micro_usd,
                    reported_prompt_tokens=reconciled.reported_prompt_tokens,
                    reported_completion_tokens=reconciled.reported_completion_tokens,
                    reported_total_tokens=reconciled.reported_total_tokens,
                    reconciled_cost_micro_usd=reconciled.reconciled_cost_micro_usd,
                    latency_ms=response.latency_ms,
                    attempts_count=total_attempts,
                    routing_decision=routing_trace,
                )

                self._audit.record(
                    event_type="routing.decision.completed",
                    actor_type="client",
                    actor_id=principal.api_key_id,
                    outcome="success",
                    request_id=request_id,
                    resource_type="budget_reservation",
                    resource_id=reservation.id,
                    metadata=routing_trace,
                )

                logger.info(
                    "chat_completion_succeeded",
                    provider=target.provider.value,
                    model=target.model_id,
                    fallback_used=target_idx > 0,
                    attempts=total_attempts,
                    latency_ms=response.latency_ms,
                    billing_certainty=reconciled.billing_certainty,
                )

                return GatewayChatResult(
                    response=response,
                    reservation_id=reservation.id,
                    pricing_version_id=estimate.pricing_version_id,
                    reconciled_cost_micro_usd=reconciled.reconciled_cost_micro_usd,
                    billing_certainty=reconciled.billing_certainty,
                    rate_limit_headers=rate_limit_headers,
                    routing_trace=routing_trace,
                )

        if last_error is not None:
            raise last_error
        raise ProviderError(
            "All configured routing targets failed",
            provider="gateway",
            category=ErrorCategory.PROVIDER_UNAVAILABLE,
            code="all_targets_failed",
        )

    def _record_denied_usage(
        self,
        *,
        request_id: str,
        principal: AuthenticatedPrincipal,
        target: RouteTarget,
        outcome: UsageOutcome,
        attempts_log: list[dict[str, Any]],
        reason: str,
        pricing_version_id: str | None = None,
        estimated_input_tokens: int = 0,
        estimated_output_tokens: int = 0,
        estimated_cost_micro_usd: int = 0,
    ) -> None:
        self._usage.record_usage(
            request_id=request_id,
            idempotency_key=f"usage:{request_id}",
            user_id=principal.user_id,
            api_key_id=principal.api_key_id,
            provider=target.provider.value,
            model_id=target.model_id,
            pricing_version_id=pricing_version_id,
            outcome=outcome,
            billing_certainty="none",
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
            estimated_cost_micro_usd=estimated_cost_micro_usd,
            reserved_cost_micro_usd=0,
            attempts_count=len(attempts_log),
            routing_decision={"denied_reason": reason, "attempts": attempts_log},
        )

    def _record_failure_usage(
        self,
        *,
        request_id: str,
        principal: AuthenticatedPrincipal,
        target: RouteTarget,
        estimate: CostEstimate,
        reservation_id: str,
        reserved_cost: int,
        outcome: UsageOutcome,
        billing_certainty: str,
        attempts_count: int,
        attempts_log: list[dict[str, Any]],
    ) -> None:
        self._usage.record_usage(
            request_id=request_id,
            idempotency_key=f"usage:{request_id}",
            user_id=principal.user_id,
            api_key_id=principal.api_key_id,
            provider=target.provider.value,
            model_id=target.model_id,
            pricing_version_id=estimate.pricing_version_id,
            reservation_id=reservation_id,
            outcome=outcome,
            billing_certainty=billing_certainty,
            estimated_input_tokens=estimate.estimated_input_tokens,
            estimated_output_tokens=estimate.estimated_output_tokens,
            estimated_cost_micro_usd=estimate.estimated_cost_micro_usd,
            reserved_cost_micro_usd=reserved_cost,
            attempts_count=attempts_count,
            routing_decision={"attempts": attempts_log},
        )
