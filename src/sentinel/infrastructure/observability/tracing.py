"""Optional OpenTelemetry tracing hooks with strict secret/prompt attribute redaction."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from sentinel.config import Settings
from sentinel.infrastructure.logging.redaction import redact_value

_TRACER_NAME = "llm-sentinel-gateway"


def configure_tracing(settings: Settings) -> None:
    """Initialize an OpenTelemetry TracerProvider only when explicitly enabled."""
    if not settings.otel_enabled:
        return
    resource = Resource.create({"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)
    trace.set_tracer_provider(provider)


@contextmanager
def safe_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[trace.Span]:
    """Start an OTEL span attaching strictly redacted, non-prompt metadata attributes."""
    tracer = trace.get_tracer(_TRACER_NAME)
    with tracer.start_as_current_span(name) as span:
        if attributes:
            sanitized = redact_value(attributes, redact_prompts=True)
            for key, value in sanitized.items():
                if isinstance(value, (str, bool, int, float)):
                    span.set_attribute(key, value)
        yield span
