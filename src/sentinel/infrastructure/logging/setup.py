"""Structured logging configuration using structlog with mandatory redaction."""

from __future__ import annotations

import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

from sentinel.config import Settings
from sentinel.infrastructure.logging.redaction import redact_value


def make_redaction_processor(*, redact_prompts: bool = True) -> structlog.types.Processor:
    """Create a structlog processor that redacts secrets and (by default) prompts."""

    def _processor(
        _logger: Any,
        _method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> MutableMapping[str, Any]:
        sanitized = redact_value(dict(event_dict), redact_prompts=redact_prompts)
        event_dict.clear()
        event_dict.update(sanitized)
        return event_dict

    return _processor


def configure_logging(settings: Settings) -> None:
    """Configure stdlib and structlog with UTC ISO timestamps and secret redaction."""
    level = getattr(logging, settings.log_level, logging.INFO)
    redact_prompts = not settings.log_prompt_content

    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        make_redaction_processor(redact_prompts=redact_prompts),
    ]

    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer()
        if settings.log_format == "json"
        else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
        force=True,
    )
    for name, logger_obj in logging.root.manager.loggerDict.items():
        if (name == "sentinel" or name.startswith("sentinel.")) and isinstance(
            logger_obj, logging.Logger
        ):
            logger_obj.disabled = False


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a bound structured logger."""
    return structlog.get_logger(name)
