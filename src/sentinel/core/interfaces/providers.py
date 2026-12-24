"""Typed provider adapter contracts, normalized requests/responses, and stream chunks."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from sentinel.core.exceptions import ProviderError
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.models import ModelCapabilities, TokenUsage


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class NormalizedChatRequest:
    """Provider-agnostic chat completion request with explicit extension escape hatch."""

    model: str
    messages: tuple[ChatMessage, ...]
    max_tokens: int
    temperature: float | None = None
    top_p: float | None = None
    stop: tuple[str, ...] = ()
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    response_format: dict[str, Any] | None = None
    provider_extensions: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NormalizedChatResponse:
    """Provider-agnostic non-streaming chat completion response."""

    id: str
    provider: str
    model: str
    content: str
    finish_reason: str
    usage: TokenUsage
    latency_ms: int
    tool_calls: tuple[dict[str, Any], ...] = ()
    raw_provider_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NormalizedStreamChunk:
    """Provider-agnostic incremental streaming event."""

    id: str
    provider: str
    model: str
    delta_content: str
    finish_reason: str | None = None
    usage: TokenUsage | None = None
    is_final: bool = False
    delta_tool_calls: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderHealthStatus:
    provider: str
    configured: bool
    detail: str
    provider_type: str = "builtin"
    enabled: bool = True


class ProviderAdapter(Protocol):
    """Common interface implemented by built-in and custom provider adapters."""

    @property
    def provider_id(self) -> str: ...

    async def generate(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> NormalizedChatResponse: ...

    def stream(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> AsyncIterator[NormalizedStreamChunk]: ...

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None: ...

    def list_models(self) -> list[ModelCapabilities]: ...

    def normalize_error(
        self,
        error: Exception,
        *,
        dispatch_confirmed: bool = False,
    ) -> ProviderError: ...

    def normalize_usage(self, raw_payload: dict[str, Any]) -> TokenUsage: ...

    def health_check(self) -> ProviderHealthStatus: ...


@runtime_checkable
class SupportsModelDiscovery(Protocol):
    """Optional capability protocol for adapters supporting live model discovery."""

    async def discover_models(
        self,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> list[str]: ...
