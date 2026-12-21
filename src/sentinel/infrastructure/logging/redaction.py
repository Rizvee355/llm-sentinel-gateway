"""Strict log and error redaction to prevent secret and prompt leakage."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"

SENSITIVE_KEY_FRAGMENTS: tuple[str, ...] = (
    "authorization",
    "api_key",
    "apikey",
    "x-api-key",
    "x-admin-key",
    "x-goog-api-key",
    "secret",
    "password",
    "passwd",
    "token",
    "credential",
    "master_key",
    "private_key",
    "pepper",
    "ciphertext",
    "cookie",
    "set-cookie",
)

PROMPT_CONTENT_KEYS: frozenset[str] = frozenset(
    {
        "messages",
        "prompt",
        "content",
        "system_instruction",
        "system",
        "delta",
        "response_text",
    }
)

# Regex patterns for well-known secret formats that might appear in free-form strings/errors
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Bearer / Basic authorization tokens
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-~+/]+=*"),
    # Gateway keys (sgw_...)
    re.compile(r"\bsgw_[A-Za-z0-9_\-]{8,}\b"),
    # Google Gemini / GCP API keys (AIza...)
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    # OpenRouter / OpenAI / Anthropic keys (sk-or-..., sk-ant-..., sk-proj-..., sk-...)
    re.compile(r"\bsk-(?:or-v1-|ant-(?:api\d+-)?|proj-|svcacct-)?[A-Za-z0-9_\-]{16,}\b"),
    # AWS Access Key IDs (AKIA / ASIA)
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    # Key-value inline assignments like api_key=xyz or key=xyz in URLs
    re.compile(r"(?i)([?&](?:key|api_key|token|secret)=)[^&\s]+"),
)


def redact_string(value: str) -> str:
    """Scrub known secret patterns from an arbitrary string."""
    result = value
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            result = pattern.sub(rf"\1{REDACTED}", result)
        else:
            result = pattern.sub(REDACTED, result)
    return result


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    # Allow explicit non-secret metadata identifiers
    if lowered in {
        "api_key_id",
        "api_key_prefix",
        "credential_mode",
        "key_id",
        "key_prefix",
        "key_version",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "max_tokens",
        "max_output_tokens",
        "estimated_input_tokens",
        "token_count",
    }:
        return False
    return any(fragment.replace("-", "_") in lowered for fragment in SENSITIVE_KEY_FRAGMENTS)


def redact_value(value: Any, *, redact_prompts: bool = True) -> Any:
    """Recursively redact sensitive fields and secret-shaped strings."""
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED
            elif redact_prompts and key_str.lower() in PROMPT_CONTENT_KEYS:
                sanitized[key_str] = "[REDACTED_PROMPT_CONTENT]"
            else:
                sanitized[key_str] = redact_value(v, redact_prompts=redact_prompts)
        return sanitized
    if isinstance(value, list):
        return [redact_value(item, redact_prompts=redact_prompts) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item, redact_prompts=redact_prompts) for item in value)
    return value
