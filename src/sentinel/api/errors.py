"""Consistent, sanitized exception-to-HTTP mapping for FastAPI."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from sentinel.core.exceptions import ErrorCategory, RateLimitError, SentinelError
from sentinel.infrastructure.logging import get_logger, redact_string

logger = get_logger(__name__)

_CATEGORY_TO_HTTP_STATUS: dict[ErrorCategory, int] = {
    ErrorCategory.AUTHENTICATION: status.HTTP_401_UNAUTHORIZED,
    ErrorCategory.AUTHORIZATION: status.HTTP_403_FORBIDDEN,
    ErrorCategory.VALIDATION: status.HTTP_400_BAD_REQUEST,
    ErrorCategory.POLICY_DENIED: status.HTTP_403_FORBIDDEN,
    ErrorCategory.BUDGET_EXCEEDED: status.HTTP_402_PAYMENT_REQUIRED,
    ErrorCategory.BUDGET_UNVERIFIABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCategory.PRICING_UNAVAILABLE: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCategory.RATE_LIMIT: status.HTTP_429_TOO_MANY_REQUESTS,
    ErrorCategory.CAPABILITY_UNSUPPORTED: status.HTTP_400_BAD_REQUEST,
    ErrorCategory.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ErrorCategory.CONFLICT: status.HTTP_409_CONFLICT,
    ErrorCategory.PROVIDER_TRANSIENT: status.HTTP_502_BAD_GATEWAY,
    ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH: status.HTTP_504_GATEWAY_TIMEOUT,
    ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH: status.HTTP_504_GATEWAY_TIMEOUT,
    ErrorCategory.PROVIDER_AUTH: status.HTTP_502_BAD_GATEWAY,
    ErrorCategory.PROVIDER_INVALID_REQUEST: status.HTTP_400_BAD_REQUEST,
    ErrorCategory.PROVIDER_RATE_LIMIT: status.HTTP_429_TOO_MANY_REQUESTS,
    ErrorCategory.PROVIDER_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCategory.PROVIDER_UNKNOWN: status.HTTP_502_BAD_GATEWAY,
    ErrorCategory.VAULT_ERROR: status.HTTP_500_INTERNAL_SERVER_ERROR,
    ErrorCategory.DATABASE_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCategory.INTERNAL: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _is_anthropic_messages_path(request: Request) -> bool:
    return request.url.path == "/v1/messages"


def error_payload(
    *,
    message: str,
    error_type: str,
    code: str,
    request_id: str | None,
    anthropic_format: bool = False,
) -> dict[str, Any]:
    """Build an OpenAI-compatible (or Anthropic-compatible) error envelope with redacted message."""
    safe_msg = redact_string(message)
    if anthropic_format:
        anthropic_type_map = {
            ErrorCategory.AUTHENTICATION.value: "authentication_error",
            ErrorCategory.AUTHORIZATION.value: "permission_error",
            ErrorCategory.POLICY_DENIED.value: "permission_error",
            ErrorCategory.VALIDATION.value: "invalid_request_error",
            ErrorCategory.CAPABILITY_UNSUPPORTED.value: "invalid_request_error",
            ErrorCategory.PROVIDER_INVALID_REQUEST.value: "invalid_request_error",
            ErrorCategory.PRICING_UNAVAILABLE.value: "invalid_request_error",
            ErrorCategory.NOT_FOUND.value: "not_found_error",
            ErrorCategory.RATE_LIMIT.value: "rate_limit_error",
            ErrorCategory.PROVIDER_RATE_LIMIT.value: "rate_limit_error",
            ErrorCategory.PROVIDER_UNAVAILABLE.value: "overloaded_error",
            ErrorCategory.BUDGET_EXCEEDED.value: "permission_error",
        }
        return {
            "type": "error",
            "error": {
                "type": anthropic_type_map.get(error_type, "api_error"),
                "message": safe_msg,
                "code": code,
            },
            "request_id": request_id,
        }
    return {
        "error": {
            "message": safe_msg,
            "type": error_type,
            "code": code,
            "request_id": request_id,
        }
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Register domain, validation, and fallback exception handlers."""

    @app.exception_handler(SentinelError)
    async def handle_sentinel_error(request: Request, exc: SentinelError) -> JSONResponse:
        http_status = _CATEGORY_TO_HTTP_STATUS.get(
            exc.category, status.HTTP_500_INTERNAL_SERVER_ERROR
        )
        req_id = _request_id(request)
        headers: dict[str, str] = {}
        if isinstance(exc, RateLimitError):
            headers["Retry-After"] = str(max(1, exc.retry_after_seconds))

        logger.warning(
            "request_domain_error",
            error_code=exc.code,
            error_category=exc.category.value,
            http_status=http_status,
            request_id=req_id,
        )
        return JSONResponse(
            status_code=http_status,
            content=error_payload(
                message=exc.message,
                error_type=exc.category.value,
                code=exc.code,
                request_id=req_id,
                anthropic_format=_is_anthropic_messages_path(request),
            ),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id = _request_id(request)
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(part) for part in first.get("loc", ()))
        msg = first.get("msg", "Request validation failed")
        safe_message = f"Invalid request field '{loc}': {msg}" if loc else str(msg)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=error_payload(
                message=safe_message,
                error_type=ErrorCategory.VALIDATION.value,
                code="invalid_request",
                request_id=req_id,
                anthropic_format=_is_anthropic_messages_path(request),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        req_id = _request_id(request)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(
                message=str(exc.detail),
                error_type="http_error",
                code=f"http_{exc.status_code}",
                request_id=req_id,
                anthropic_format=_is_anthropic_messages_path(request),
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = _request_id(request)
        logger.error(
            "unhandled_server_exception",
            exception_type=type(exc).__name__,
            request_id=req_id,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_payload(
                message="An internal gateway error occurred.",
                error_type=ErrorCategory.INTERNAL.value,
                code="internal_error",
                request_id=req_id,
                anthropic_format=_is_anthropic_messages_path(request),
            ),
        )
