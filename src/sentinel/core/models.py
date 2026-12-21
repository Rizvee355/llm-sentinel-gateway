"""Core domain models, enums, and fixed-precision monetary accounting utilities.

All monetary amounts in LLM Sentinel Gateway use fixed-precision integer micro-USD:
    1 USD = 1_000_000 micro-USD ($0.000001 per micro-USD).
Floating-point arithmetic is strictly prohibited for monetary accounting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

MICRO_USD_PER_USD: int = 1_000_000
TOKENS_PER_MILLION: int = 1_000_000


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def compute_cost_micro_usd(
    *,
    input_tokens: int,
    output_tokens: int,
    input_price_per_million_micro_usd: int,
    output_price_per_million_micro_usd: int,
) -> int:
    """Compute exact integer cost in micro-USD using conservative ceiling rounding.

    Both token counts and per-million rates must be non-negative integers.
    Summation happens in pico-USD (10^-12 USD) before a single ceiling division
    by 1_000_000 to avoid double-rounding drift while guaranteeing the gateway
    never under-accounts fractional micro-dollars.
    """
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("Token counts must be non-negative integers")
    if input_price_per_million_micro_usd < 0 or output_price_per_million_micro_usd < 0:
        raise ValueError("Prices must be non-negative integers")

    total_pico_usd = (
        input_tokens * input_price_per_million_micro_usd
        + output_tokens * output_price_per_million_micro_usd
    )
    if total_pico_usd == 0:
        return 0
    return (total_pico_usd + TOKENS_PER_MILLION - 1) // TOKENS_PER_MILLION


def format_micro_usd(amount_micro_usd: int) -> str:
    """Format an integer micro-USD value as a decimal USD string without floats."""
    sign = "-" if amount_micro_usd < 0 else ""
    abs_val = abs(amount_micro_usd)
    dollars = abs_val // MICRO_USD_PER_USD
    remainder = abs_val % MICRO_USD_PER_USD
    return f"{sign}{dollars}.{remainder:06d}"


class ProviderId(StrEnum):
    """Supported upstream LLM providers."""

    GEMINI = "gemini"
    OPENROUTER = "openrouter"
    BEDROCK = "bedrock"


class CredentialMode(StrEnum):
    EXTERNAL = "external"
    VAULT = "vault"


class BudgetScope(StrEnum):
    GLOBAL = "global"
    USER = "user"
    API_KEY = "api_key"


class BudgetPeriod(StrEnum):
    DAILY = "daily"
    MONTHLY = "monthly"
    PER_REQUEST = "per_request"


class ReservationStatus(StrEnum):
    RESERVED = "reserved"
    SETTLED = "settled"
    RELEASED = "released"
    UNKNOWN_OUTCOME = "unknown_outcome"


class UsageOutcome(StrEnum):
    COMPLETED = "completed"
    FAILED_PRE_DISPATCH = "failed_pre_dispatch"
    FAILED_POST_DISPATCH = "failed_post_dispatch"
    UNKNOWN_OUTCOME = "unknown_outcome"
    STREAM_DISCONNECTED = "stream_disconnected"
    BUDGET_DENIED = "budget_denied"
    RATE_LIMITED = "rate_limited"
    POLICY_DENIED = "policy_denied"


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Provider-reported token usage. None fields mean provider omitted metadata."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    raw_metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_complete(self) -> bool:
        return (
            self.prompt_tokens is not None
            and self.completion_tokens is not None
            and self.prompt_tokens >= 0
            and self.completion_tokens >= 0
        )


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Explicit capability matrix for a provider model."""

    provider: ProviderId
    model_id: str
    supports_streaming: bool = True
    supports_system_messages: bool = True
    supports_tools: bool = False
    supports_temperature: bool = True
    supports_stream_usage: bool = True
    max_context_tokens: int = 128_000
    max_output_tokens: int = 8192
