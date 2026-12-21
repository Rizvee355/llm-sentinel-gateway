"""SSRF defense and strict endpoint/model identifier allowlisting for provider adapters."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from sentinel.core.exceptions import PolicyDeniedError, ValidationError

_SAFE_MODEL_SEGMENT = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")
_SAFE_OPENROUTER_MODEL = re.compile(r"^[A-Za-z0-9._\-]{1,64}/[A-Za-z0-9._\-:]{1,128}$")
_SAFE_BEDROCK_MODEL = re.compile(r"^[A-Za-z0-9._\-:/]{3,256}$")


def validate_provider_url(url: str, *, allowed_hosts: frozenset[str]) -> str:
    """Validate that an outbound provider URL strictly matches HTTPS + allowlisted host."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise PolicyDeniedError(
            "Outbound provider endpoint must use HTTPS",
            code="ssrf_invalid_scheme",
        )
    if parsed.username or parsed.password:
        raise PolicyDeniedError(
            "Outbound provider endpoint must not contain embedded credentials",
            code="ssrf_embedded_userinfo",
        )
    hostname = (parsed.hostname or "").lower()
    if hostname not in allowed_hosts:
        raise PolicyDeniedError(
            f"Outbound provider host '{hostname}' is not in the adapter allowlist",
            code="ssrf_host_blocked",
        )
    if ".." in parsed.path:
        raise PolicyDeniedError(
            "Outbound provider endpoint path traversal blocked",
            code="ssrf_path_traversal",
        )
    return url


def validate_gemini_model_id(model_id: str) -> str:
    """Validate Gemini model identifier before interpolating into URL path."""
    if not _SAFE_MODEL_SEGMENT.match(model_id) or ".." in model_id:
        raise ValidationError(
            f"Invalid Gemini model identifier: '{model_id}'",
            code="invalid_model_id",
        )
    return model_id


def validate_openrouter_model_id(model_id: str) -> str:
    """Validate OpenRouter provider/model slug identifier."""
    if not _SAFE_OPENROUTER_MODEL.match(model_id) or ".." in model_id:
        raise ValidationError(
            f"Invalid OpenRouter model identifier: '{model_id}'",
            code="invalid_model_id",
        )
    return model_id


def validate_bedrock_model_id(model_id: str) -> str:
    """Validate AWS Bedrock model ID or inference profile ID."""
    if not _SAFE_BEDROCK_MODEL.match(model_id) or ".." in model_id:
        raise ValidationError(
            f"Invalid AWS Bedrock model identifier: '{model_id}'",
            code="invalid_model_id",
        )
    return model_id
