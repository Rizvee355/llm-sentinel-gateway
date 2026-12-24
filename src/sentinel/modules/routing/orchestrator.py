"""Deterministic, policy-preserving inference orchestrator for sync and SSE streaming requests.

Request execution order (strictly enforced for both sync and streaming paths):
1. Authenticated principal & scope verified at transport boundary
2. Single-instance per-key rate-limit & concurrency admission lease
3. Deterministic routing plan resolution
4. Per-target, per-attempt admission & execution:
   a. Model allowlist policy check (applies to every fallback target too)
   b. Provider capability validation
   c. Versioned pricing lookup & conservative upper-bound cost preflight
   d. Fallback cost-exposure ceiling check (no silent spend increase on fallback)
   e. Atomic SQLite ``BEGIN IMMEDIATE`` budget reservation BEFORE dispatch
   f. Scoped provider credential resolution
   g. Bounded-deadline provider dispatch (generate or stream)
   h. Usage reconciliation & idempotent settlement / release / unknown-outcome hold
5. Auditable usage record, routing decision trace, and real operational metrics
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from sentinel.config import Settings
from sentinel.core.exceptions import (
    BudgetExceededError,
    BudgetVerificationError,
    CapabilityUnsupportedError,
    DatabaseUnavailableError,
    ErrorCategory,
    PolicyDeniedError,
    PricingUnavailableError,
    ProviderError,
    RateLimitError,
    SentinelError,
)
from sentinel.core.interfaces.credentials import CredentialResolver
from sentinel.core.interfaces.providers import (
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedStreamChunk,
)
from sentinel.core.models import TokenUsage, UsageOutcome
from sentinel.infrastructure.logging import get_logger, redact_string
from sentinel.infrastructure.observability import GatewayMetrics, safe_span
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthenticatedPrincipal
from sentinel.modules.budgets import BudgetService
from sentinel.modules.providers import ProviderRegistry
from sentinel.modules.rate_limits import ConcurrencyLease, RateLimitHeaders, RateLimitService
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


class ActiveGatewayStream:
    """Managed SSE stream owning its concurrency lease, reservation accounting, and cleanup."""

    def __init__(
        self,
        *,
        request_id: str,
        principal: AuthenticatedPrincipal,
        target: RouteTarget,
        estimate: CostEstimate,
        reservation_id: str,
        reserved_cost: int,
        lease: ConcurrencyLease,
        first_chunk: NormalizedStreamChunk,
        remaining_stream: AsyncIterator[NormalizedStreamChunk],
        started_at: float,
        attempts_count: int,
        attempts_log: list[dict[str, Any]],
        fallback_used: bool,
        policy_alias: str | None,
        requested_model: str,
        budgets: BudgetService,
        usage: UsageAndPricingService,
        audit: AuditService,
        metrics: GatewayMetrics,
    ) -> None:
        self.request_id = request_id
        self.target = target
        self.reservation_id = reservation_id
        self.pricing_version_id = estimate.pricing_version_id
        self.rate_limit_headers = lease.headers
        self._principal = principal
        self._estimate = estimate
        self._reserved_cost = reserved_cost
        self._lease = lease
        self._first_chunk = first_chunk
        self._stream = remaining_stream
        self._started_at = started_at
        self._attempts_count = attempts_count
        self._attempts_log = attempts_log
        self._fallback_used = fallback_used
        self._policy_alias = policy_alias
        self._requested_model = requested_model
        self._budgets = budgets
        self._usage = usage
        self._audit = audit
        self._metrics = metrics

    def response_headers(self) -> dict[str, str]:
        return {
            **self.rate_limit_headers.to_http_headers(),
            "X-Sentinel-Provider": str(self.target.provider),
            "X-Sentinel-Model": self.target.model_id,
            "X-Sentinel-Reservation-ID": self.reservation_id,
            "X-Accel-Buffering": "no",
        }

    async def iter_sse_events(
        self,
        *,
        is_disconnected: Callable[[], Awaitable[bool]],
    ) -> AsyncIterator[str]:
        """Yield OpenAI-compatible SSE frames and settle accounting safely on every exit path."""
        self._metrics.inc_active_streams()
        created_ts = int(time.time())
        final_usage: TokenUsage | None = None
        sent_role = False
        completed_cleanly = False
        disconnected = False
        stream_error: ProviderError | None = None

        def _format_chunk(chunk: NormalizedStreamChunk, include_role: bool) -> str:
            delta: dict[str, Any] = {}
            if include_role:
                delta["role"] = "assistant"
            if chunk.delta_content:
                delta["content"] = chunk.delta_content
            if chunk.delta_tool_calls:
                delta["tool_calls"] = [dict(tc) for tc in chunk.delta_tool_calls]
            payload: dict[str, Any] = {
                "id": chunk.id,
                "object": "chat.completion.chunk",
                "created": created_ts,
                "model": chunk.model,
                "choices": [
                    {
                        "index": 0,
                        "delta": delta,
                        "finish_reason": chunk.finish_reason if chunk.is_final else None,
                    }
                ],
            }
            if chunk.is_final and chunk.usage is not None and chunk.usage.is_complete:
                payload["usage"] = {
                    "prompt_tokens": chunk.usage.prompt_tokens,
                    "completion_tokens": chunk.usage.completion_tokens,
                    "total_tokens": chunk.usage.total_tokens,
                }
            return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"

        try:
            # Emit first already-probed chunk
            if self._first_chunk.usage is not None and self._first_chunk.usage.is_complete:
                final_usage = self._first_chunk.usage
            yield _format_chunk(self._first_chunk, include_role=not sent_role)
            sent_role = True

            if not self._first_chunk.is_final:
                async for chunk in self._stream:
                    if await is_disconnected():
                        disconnected = True
                        break
                    if chunk.usage is not None and chunk.usage.is_complete:
                        final_usage = chunk.usage
                    yield _format_chunk(chunk, include_role=not sent_role)
                    sent_role = True

            if not disconnected:
                completed_cleanly = True
                yield "data: [DONE]\n\n"
        except asyncio.CancelledError:
            disconnected = True
            raise
        except ProviderError as err:
            stream_error = err
            err_frame = {
                "error": {
                    "message": redact_string(err.message),
                    "type": err.category.value,
                    "code": err.code,
                    "request_id": self.request_id,
                }
            }
            yield f"data: {json.dumps(err_frame, separators=(',', ':'))}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as exc:
            stream_error = ProviderError(
                f"Stream interrupted unexpectedly ({type(exc).__name__})",
                provider=str(self.target.provider),
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="stream_interrupted",
                dispatch_confirmed=True,
            )
            err_frame = {
                "error": {
                    "message": redact_string(stream_error.message),
                    "type": stream_error.category.value,
                    "code": stream_error.code,
                    "request_id": self.request_id,
                }
            }
            yield f"data: {json.dumps(err_frame, separators=(',', ':'))}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            # Ensure upstream HTTP/boto3 stream closes immediately on disconnect/error
            aclose = getattr(self._stream, "aclose", None)
            if callable(aclose):
                try:
                    close_coro = aclose()
                    if asyncio.iscoroutine(close_coro):
                        await close_coro
                except Exception:
                    logger.warning("stream_upstream_close_error", request_id=self.request_id)

            latency_ms = int((time.perf_counter() - self._started_at) * 1000)
            self._finalize_accounting(
                completed_cleanly=completed_cleanly,
                disconnected=disconnected,
                stream_error=stream_error,
                final_usage=final_usage,
                latency_ms=latency_ms,
            )
            self._metrics.dec_active_streams()
            self._lease.release()

    async def iter_anthropic_sse_events(
        self,
        *,
        is_disconnected: Callable[[], Awaitable[bool]],
    ) -> AsyncIterator[str]:
        """Yield Anthropic Messages API typed SSE events with identical accounting guarantees."""
        self._metrics.inc_active_streams()
        final_usage: TokenUsage | None = None
        completed_cleanly = False
        disconnected = False
        stream_error: ProviderError | None = None
        msg_id = (
            self._first_chunk.id
            if self._first_chunk.id.startswith("msg_")
            else f"msg_{self._first_chunk.id.replace('chatcmpl-', '')}"
        )
        stop_reason_map = {
            "stop": "end_turn",
            "length": "max_tokens",
            "tool_calls": "tool_use",
            "content_filter": "refusal",
        }
        next_block_index = 0
        text_block_index: int | None = None
        tool_block_indices: dict[int, int] = {}
        open_blocks: set[int] = set()
        last_finish_reason = "end_turn"

        def _sse(event: str, data: dict[str, Any]) -> str:
            return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"

        def _emit_chunk(chunk: NormalizedStreamChunk) -> list[str]:
            nonlocal next_block_index, text_block_index, last_finish_reason
            frames: list[str] = []
            if chunk.delta_content:
                if text_block_index is None:
                    text_block_index = next_block_index
                    next_block_index += 1
                    open_blocks.add(text_block_index)
                    frames.append(
                        _sse(
                            "content_block_start",
                            {
                                "type": "content_block_start",
                                "index": text_block_index,
                                "content_block": {"type": "text", "text": ""},
                            },
                        )
                    )
                frames.append(
                    _sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": text_block_index,
                            "delta": {"type": "text_delta", "text": chunk.delta_content},
                        },
                    )
                )

            for tc in chunk.delta_tool_calls:
                tc_idx = int(tc.get("index", 0))
                raw_fn = tc.get("function")
                fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
                if tc_idx not in tool_block_indices:
                    block_idx = next_block_index
                    next_block_index += 1
                    tool_block_indices[tc_idx] = block_idx
                    open_blocks.add(block_idx)
                    frames.append(
                        _sse(
                            "content_block_start",
                            {
                                "type": "content_block_start",
                                "index": block_idx,
                                "content_block": {
                                    "type": "tool_use",
                                    "id": str(tc.get("id") or f"toolu_{tc_idx}"),
                                    "name": str(fn.get("name") or ""),
                                    "input": {},
                                },
                            },
                        )
                    )
                args_delta = fn.get("arguments")
                if isinstance(args_delta, str) and args_delta:
                    frames.append(
                        _sse(
                            "content_block_delta",
                            {
                                "type": "content_block_delta",
                                "index": tool_block_indices[tc_idx],
                                "delta": {
                                    "type": "input_json_delta",
                                    "partial_json": args_delta,
                                },
                            },
                        )
                    )

            if chunk.is_final and chunk.finish_reason:
                last_finish_reason = stop_reason_map.get(chunk.finish_reason, "end_turn")
            return frames

        try:
            yield _sse(
                "message_start",
                {
                    "type": "message_start",
                    "message": {
                        "id": msg_id,
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "model": self.target.model_id,
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": {"input_tokens": 0, "output_tokens": 0},
                    },
                },
            )

            if self._first_chunk.usage is not None and self._first_chunk.usage.is_complete:
                final_usage = self._first_chunk.usage
            for frame in _emit_chunk(self._first_chunk):
                yield frame

            if not self._first_chunk.is_final:
                async for chunk in self._stream:
                    if await is_disconnected():
                        disconnected = True
                        break
                    if chunk.usage is not None and chunk.usage.is_complete:
                        final_usage = chunk.usage
                    for frame in _emit_chunk(chunk):
                        yield frame

            if not disconnected:
                for idx in sorted(open_blocks):
                    yield _sse("content_block_stop", {"type": "content_block_stop", "index": idx})
                usage_delta: dict[str, Any] = {
                    "output_tokens": final_usage.completion_tokens
                    if final_usage is not None and final_usage.completion_tokens is not None
                    else 0,
                }
                if final_usage is not None and final_usage.prompt_tokens is not None:
                    usage_delta["input_tokens"] = final_usage.prompt_tokens
                yield _sse(
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": last_finish_reason, "stop_sequence": None},
                        "usage": usage_delta,
                    },
                )
                yield _sse("message_stop", {"type": "message_stop"})
                completed_cleanly = True
        except asyncio.CancelledError:
            disconnected = True
            raise
        except ProviderError as err:
            stream_error = err
            yield _sse(
                "error",
                {
                    "type": "error",
                    "error": {
                        "type": "api_error",
                        "message": redact_string(err.message),
                    },
                },
            )
        except Exception as exc:
            stream_error = ProviderError(
                f"Stream interrupted unexpectedly ({type(exc).__name__})",
                provider=str(self.target.provider),
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="stream_interrupted",
                dispatch_confirmed=True,
            )
            yield _sse(
                "error",
                {
                    "type": "error",
                    "error": {
                        "type": "api_error",
                        "message": redact_string(stream_error.message),
                    },
                },
            )
        finally:
            aclose = getattr(self._stream, "aclose", None)
            if callable(aclose):
                try:
                    close_coro = aclose()
                    if asyncio.iscoroutine(close_coro):
                        await close_coro
                except Exception:
                    logger.warning("stream_upstream_close_error", request_id=self.request_id)

            latency_ms = int((time.perf_counter() - self._started_at) * 1000)
            self._finalize_accounting(
                completed_cleanly=completed_cleanly,
                disconnected=disconnected,
                stream_error=stream_error,
                final_usage=final_usage,
                latency_ms=latency_ms,
            )
            self._metrics.dec_active_streams()
            self._lease.release()

    def _finalize_accounting(
        self,
        *,
        completed_cleanly: bool,
        disconnected: bool,
        stream_error: ProviderError | None,
        final_usage: TokenUsage | None,
        latency_ms: int,
    ) -> None:
        routing_trace = {
            "requested_model": self._requested_model,
            "policy_alias": self._policy_alias,
            "selected_provider": str(self.target.provider),
            "selected_model": self.target.model_id,
            "fallback_used": self._fallback_used,
            "stream": True,
            "attempts": self._attempts_log,
        }

        if disconnected:
            # Client disconnected after upstream began generating -> conservative hold, NEVER refund
            self._budgets.mark_unknown_outcome(
                self.reservation_id,
                reason="client_disconnected_mid_stream",
            )
            self._usage.record_usage(
                request_id=self.request_id,
                idempotency_key=f"usage:{self.request_id}",
                user_id=self._principal.user_id,
                api_key_id=self._principal.api_key_id,
                provider=str(self.target.provider),
                model_id=self.target.model_id,
                pricing_version_id=self._estimate.pricing_version_id,
                reservation_id=self.reservation_id,
                outcome=UsageOutcome.STREAM_DISCONNECTED,
                billing_certainty="unknown",
                estimated_input_tokens=self._estimate.estimated_input_tokens,
                estimated_output_tokens=self._estimate.estimated_output_tokens,
                estimated_cost_micro_usd=self._estimate.estimated_cost_micro_usd,
                reserved_cost_micro_usd=self._reserved_cost,
                reconciled_cost_micro_usd=None,
                latency_ms=latency_ms,
                attempts_count=self._attempts_count,
                routing_decision={**routing_trace, "disconnect": True},
            )
            self._metrics.record_request_outcome(
                provider=str(self.target.provider),
                outcome=UsageOutcome.STREAM_DISCONNECTED.value,
                latency_ms=latency_ms,
            )
            return

        if stream_error is not None or not completed_cleanly:
            reason = stream_error.code if stream_error is not None else "stream_incomplete"
            self._budgets.mark_unknown_outcome(
                self.reservation_id,
                reason=f"stream_midstream_error:{reason}",
            )
            self._usage.record_usage(
                request_id=self.request_id,
                idempotency_key=f"usage:{self.request_id}",
                user_id=self._principal.user_id,
                api_key_id=self._principal.api_key_id,
                provider=str(self.target.provider),
                model_id=self.target.model_id,
                pricing_version_id=self._estimate.pricing_version_id,
                reservation_id=self.reservation_id,
                outcome=UsageOutcome.UNKNOWN_OUTCOME,
                billing_certainty="unknown",
                estimated_input_tokens=self._estimate.estimated_input_tokens,
                estimated_output_tokens=self._estimate.estimated_output_tokens,
                estimated_cost_micro_usd=self._estimate.estimated_cost_micro_usd,
                reserved_cost_micro_usd=self._reserved_cost,
                reconciled_cost_micro_usd=None,
                latency_ms=latency_ms,
                attempts_count=self._attempts_count,
                routing_decision={**routing_trace, "stream_error": reason},
            )
            self._metrics.record_request_outcome(
                provider=str(self.target.provider),
                outcome=UsageOutcome.UNKNOWN_OUTCOME.value,
                latency_ms=latency_ms,
            )
            return

        # Clean stream completion -> reconcile if usage present, else conservative unknown hold
        reconciled = self._usage.reconcile_usage(
            pricing_version_id=self._estimate.pricing_version_id,
            usage=final_usage,
        )
        if (
            reconciled.billing_certainty == "reconciled"
            and reconciled.reconciled_cost_micro_usd is not None
        ):
            self._budgets.settle(
                self.reservation_id,
                reconciled_cost_micro_usd=reconciled.reconciled_cost_micro_usd,
                reason="reconciled_from_stream_usage",
            )
        else:
            self._budgets.mark_unknown_outcome(
                self.reservation_id,
                reason="stream_completed_without_usage_metadata",
            )
            self._metrics.record_unknown_hold()

        self._usage.record_usage(
            request_id=self.request_id,
            idempotency_key=f"usage:{self.request_id}",
            user_id=self._principal.user_id,
            api_key_id=self._principal.api_key_id,
            provider=str(self.target.provider),
            model_id=self.target.model_id,
            pricing_version_id=self._estimate.pricing_version_id,
            reservation_id=self.reservation_id,
            outcome=UsageOutcome.COMPLETED,
            billing_certainty=reconciled.billing_certainty,
            estimated_input_tokens=self._estimate.estimated_input_tokens,
            estimated_output_tokens=self._estimate.estimated_output_tokens,
            estimated_cost_micro_usd=self._estimate.estimated_cost_micro_usd,
            reserved_cost_micro_usd=self._reserved_cost,
            reported_prompt_tokens=reconciled.reported_prompt_tokens,
            reported_completion_tokens=reconciled.reported_completion_tokens,
            reported_total_tokens=reconciled.reported_total_tokens,
            reconciled_cost_micro_usd=reconciled.reconciled_cost_micro_usd,
            latency_ms=latency_ms,
            attempts_count=self._attempts_count,
            routing_decision=routing_trace,
        )
        self._audit.record(
            event_type="routing.stream.completed",
            actor_type="client",
            actor_id=self._principal.api_key_id,
            outcome="success",
            request_id=self.request_id,
            resource_type="budget_reservation",
            resource_id=self.reservation_id,
            metadata={
                "provider": str(self.target.provider),
                "model": self.target.model_id,
                "billing_certainty": reconciled.billing_certainty,
                "fallback_used": self._fallback_used,
            },
        )
        self._metrics.record_request_outcome(
            provider=str(self.target.provider),
            outcome=UsageOutcome.COMPLETED.value,
            latency_ms=latency_ms,
            fallback_used=self._fallback_used,
        )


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
        metrics: GatewayMetrics | None = None,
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
        self._metrics = metrics or GatewayMetrics()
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
            f"{target.provider!s}:{target.model_id}",
        )
        if not any(principal.is_model_allowed(c) for c in candidates):
            raise PolicyDeniedError(
                f"API key is not permitted to invoke target "
                f"'{target.provider!s}:{target.model_id}'",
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
                f"Model '{target.model_id}' is not registered on provider '{target.provider}'"
            )
        if request.stream and not caps.supports_streaming:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider}:{target.model_id}' does not support streaming"
            )
        if request.tools and not caps.supports_tools:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider}:{target.model_id}' does not support tools"
            )
        if request.response_format is not None and not caps.supports_structured_output:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider}:{target.model_id}' does not support structured output "
                "(response_format)"
            )
        if request.temperature is not None and not caps.supports_temperature:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider}:{target.model_id}' does not support custom temperature"
            )
        if request.top_p is not None and not caps.supports_top_p:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider}:{target.model_id}' does not support custom top_p"
            )
        if request.stop and not caps.supports_stop:
            raise CapabilityUnsupportedError(
                f"Model '{target.provider}:{target.model_id}' does not support stop sequences"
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
        try:
            lease = self._rate_limits.acquire(
                principal.api_key_id,
                rpm_override=principal.rate_limit_rpm,
                max_concurrency_override=principal.max_concurrency,
            )
        except RateLimitError:
            self._metrics.record_rate_limit_denial()
            raise

        try:
            with safe_span(
                "gateway.chat_completion",
                {"request_id": request_id, "requested_model": request.model, "stream": False},
            ):
                return await self._execute_within_lease(
                    request_id=request_id,
                    principal=principal,
                    request=request,
                    rate_limit_headers=lease.headers,
                )
        finally:
            lease.release()

    async def prepare_chat_stream(
        self,
        *,
        request_id: str,
        principal: AuthenticatedPrincipal,
        request: NormalizedChatRequest,
    ) -> ActiveGatewayStream:
        """Run admission, atomic budget reservation, routing, and open provider stream.

        Probes the first chunk before returning HTTP 200 SSE so pre-dispatch errors
        (budget denial, auth failure, rate limit, pre-dispatch timeout) return standard
        JSON HTTP error responses and permit safe pre-stream fallback.
        """
        try:
            lease = self._rate_limits.acquire(
                principal.api_key_id,
                rpm_override=principal.rate_limit_rpm,
                max_concurrency_override=principal.max_concurrency,
            )
        except RateLimitError:
            self._metrics.record_rate_limit_denial()
            raise

        try:
            return await self._open_stream_within_lease(
                request_id=request_id,
                principal=principal,
                request=request,
                lease=lease,
            )
        except Exception:
            lease.release()
            raise

    async def _open_stream_within_lease(
        self,
        *,
        request_id: str,
        principal: AuthenticatedPrincipal,
        request: NormalizedChatRequest,
        lease: ConcurrencyLease,
    ) -> ActiveGatewayStream:
        plan = self._routing.resolve_route(request.model)
        deadline = time.monotonic() + self._settings.max_total_request_timeout_seconds
        base_timeout = plan.timeout_seconds or self._settings.default_provider_timeout_seconds

        attempts_log: list[dict[str, Any]] = []
        primary_estimated_cost: int | None = None
        last_error: SentinelError | None = None
        total_attempts = 0

        for target_idx, target in enumerate(plan.targets):
            attempt_request = replace(request, model=target.model_id, stream=True)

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

            self._check_target_capabilities(attempt_request, target)
            estimate = self._usage.estimate_request_cost(
                provider=target.provider,
                request=attempt_request,
            )

            if target_idx == 0:
                primary_estimated_cost = estimate.estimated_cost_micro_usd
            elif (
                primary_estimated_cost is not None
                and not plan.allow_cost_increase_on_fallback
                and estimate.estimated_cost_micro_usd > primary_estimated_cost
            ):
                if last_error is not None:
                    raise last_error
                raise PolicyDeniedError(
                    "Fallback blocked because target estimated cost exceeds primary target ceiling",
                    code="fallback_cost_increase_denied",
                )

            max_attempts_here = 1 + plan.max_retries_per_target
            for attempt_idx in range(max_attempts_here):
                remaining_secs = deadline - time.monotonic()
                if remaining_secs <= 0.1:
                    raise ProviderError(
                        "Total gateway request deadline exceeded before opening stream",
                        provider=str(target.provider),
                        category=ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH,
                        code="gateway_deadline_exceeded",
                    )

                total_attempts += 1
                attempt_timeout = min(base_timeout, remaining_secs)

                try:
                    reservation = self._budgets.reserve(
                        request_id=request_id,
                        idempotency_key=f"{request_id}:stream:t{target_idx}:a{attempt_idx}",
                        user_id=principal.user_id,
                        api_key_id=principal.api_key_id,
                        provider=str(target.provider),
                        model_id=target.model_id,
                        pricing_version_id=estimate.pricing_version_id,
                        estimated_cost_micro_usd=estimate.estimated_cost_micro_usd,
                    )
                except (BudgetExceededError, BudgetVerificationError) as exc:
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

                adapter = self._registry.get(target.provider)
                requires_key = bool(getattr(adapter, "requires_api_key", True))
                try:
                    credentials = self._credentials.resolve(target.provider, required=requires_key)
                except SentinelError as exc:
                    self._budgets.release(
                        reservation.id,
                        dispatch_confirmed=False,
                        reason=exc.code,
                    )
                    raise

                adapter = self._registry.get(target.provider)
                started_at = time.perf_counter()
                stream_iter = adapter.stream(
                    attempt_request,
                    credentials,
                    timeout_seconds=attempt_timeout,
                )
                try:
                    first_chunk = await anext(stream_iter)
                except StopAsyncIteration:
                    first_chunk = NormalizedStreamChunk(
                        id=f"chatcmpl-{request_id[-16:]}",
                        provider=target.provider,
                        model=target.model_id,
                        delta_content="",
                        finish_reason="stop",
                        usage=None,
                        is_final=True,
                    )
                except ProviderError as err:
                    last_error = err
                    attempts_log.append(
                        {
                            "target": f"{target.provider!s}:{target.model_id}",
                            "attempt": attempt_idx + 1,
                            "error_category": err.category.value,
                            "error_code": err.code,
                            "dispatch_confirmed": err.dispatch_confirmed,
                        }
                    )
                    if err.dispatch_confirmed:
                        self._budgets.mark_unknown_outcome(
                            reservation.id,
                            reason=f"stream_open_error_post_dispatch:{err.code}",
                        )
                    else:
                        self._budgets.release(
                            reservation.id,
                            dispatch_confirmed=False,
                            reason=f"stream_open_error_pre_dispatch:{err.code}",
                        )

                    can_retry = (
                        err.retryable
                        and (attempt_idx + 1) < max_attempts_here
                        and (deadline - time.monotonic()) > 0.25
                    )
                    if can_retry:
                        await asyncio.sleep(self._retry_base_delay_seconds * (2**attempt_idx))
                        continue

                    can_fallback = (
                        plan.allow_fallback
                        and err.fallback_eligible
                        and (target_idx + 1) < len(plan.targets)
                        and (deadline - time.monotonic()) > 0.25
                    )
                    if can_fallback:
                        break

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

                # First chunk opened cleanly -> hand off active stream + lease to StreamingResponse
                attempts_log.append(
                    {
                        "target": f"{target.provider!s}:{target.model_id}",
                        "attempt": attempt_idx + 1,
                        "outcome": "stream_opened",
                    }
                )
                return ActiveGatewayStream(
                    request_id=request_id,
                    principal=principal,
                    target=target,
                    estimate=estimate,
                    reservation_id=reservation.id,
                    reserved_cost=reservation.reserved_cost_micro_usd,
                    lease=lease,
                    first_chunk=first_chunk,
                    remaining_stream=stream_iter,
                    started_at=started_at,
                    attempts_count=total_attempts,
                    attempts_log=attempts_log,
                    fallback_used=target_idx > 0,
                    policy_alias=plan.policy_alias,
                    requested_model=request.model,
                    budgets=self._budgets,
                    usage=self._usage,
                    audit=self._audit,
                    metrics=self._metrics,
                )

        if last_error is not None:
            raise last_error
        raise ProviderError(
            "All configured streaming routing targets failed",
            provider="gateway",
            category=ErrorCategory.PROVIDER_UNAVAILABLE,
            code="all_targets_failed",
        )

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

            self._check_target_capabilities(attempt_request, target)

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
                        "target": f"{target.provider!s}:{target.model_id}",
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
                        provider=str(target.provider),
                        category=ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH,
                        code="gateway_deadline_exceeded",
                        retryable=False,
                        fallback_eligible=False,
                        dispatch_confirmed=False,
                    )

                total_attempts += 1
                attempt_timeout = min(base_timeout, remaining_budget_secs)

                try:
                    reservation = self._budgets.reserve(
                        request_id=request_id,
                        idempotency_key=f"{request_id}:t{target_idx}:a{attempt_idx}",
                        user_id=principal.user_id,
                        api_key_id=principal.api_key_id,
                        provider=str(target.provider),
                        model_id=target.model_id,
                        pricing_version_id=estimate.pricing_version_id,
                        estimated_cost_micro_usd=estimate.estimated_cost_micro_usd,
                    )
                except (BudgetExceededError, BudgetVerificationError) as exc:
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

                adapter = self._registry.get(target.provider)
                requires_key = bool(getattr(adapter, "requires_api_key", True))
                try:
                    credentials = self._credentials.resolve(target.provider, required=requires_key)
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
                                "target": f"{target.provider!s}:{target.model_id}",
                                "attempt": attempt_idx + 1,
                                "outcome": exc.code,
                                "dispatch_confirmed": False,
                            },
                        ],
                    )
                    raise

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
                            "target": f"{target.provider!s}:{target.model_id}",
                            "attempt": attempt_idx + 1,
                            "error_category": err.category.value,
                            "error_code": err.code,
                            "upstream_status": err.upstream_status,
                            "dispatch_confirmed": err.dispatch_confirmed,
                            "retryable": err.retryable,
                            "fallback_eligible": err.fallback_eligible,
                        }
                    )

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
                        break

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
                    self._budgets.mark_unknown_outcome(
                        reservation.id,
                        reason="missing_or_malformed_provider_usage",
                    )
                    self._metrics.record_unknown_hold()

                attempts_log.append(
                    {
                        "target": f"{target.provider!s}:{target.model_id}",
                        "attempt": attempt_idx + 1,
                        "outcome": "succeeded",
                        "latency_ms": response.latency_ms,
                        "billing_certainty": reconciled.billing_certainty,
                    }
                )
                routing_trace = {
                    "requested_model": request.model,
                    "policy_alias": plan.policy_alias,
                    "selected_provider": str(target.provider),
                    "selected_model": target.model_id,
                    "fallback_used": target_idx > 0,
                    "attempts": attempts_log,
                }

                self._usage.record_usage(
                    request_id=request_id,
                    idempotency_key=f"usage:{request_id}",
                    user_id=principal.user_id,
                    api_key_id=principal.api_key_id,
                    provider=str(target.provider),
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

                self._metrics.record_request_outcome(
                    provider=str(target.provider),
                    outcome=UsageOutcome.COMPLETED.value,
                    latency_ms=response.latency_ms,
                    fallback_used=target_idx > 0,
                )

                logger.info(
                    "chat_completion_succeeded",
                    provider=str(target.provider),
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
        try:
            self._usage.record_usage(
                request_id=request_id,
                idempotency_key=f"usage:{request_id}",
                user_id=principal.user_id,
                api_key_id=principal.api_key_id,
                provider=str(target.provider),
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
        except DatabaseUnavailableError:
            logger.warning(
                "denied_usage_record_skipped_db_unavailable",
                request_id=request_id,
                reason=reason,
            )
        self._metrics.record_request_outcome(
            provider=str(target.provider),
            outcome=outcome.value,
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
            provider=str(target.provider),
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
        self._metrics.record_request_outcome(
            provider=str(target.provider),
            outcome=outcome.value,
        )
