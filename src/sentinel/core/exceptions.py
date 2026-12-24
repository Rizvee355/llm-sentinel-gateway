"""Domain exception hierarchy for LLM Sentinel Gateway.

Domain errors carry structured error codes, safe client-facing messages, and retry
classification without importing HTTP frameworks or exposing sensitive details.
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCategory(StrEnum):
    """Normalized error categories governing retry and fallback eligibility."""

    AUTHENTICATION = "authentication_error"
    AUTHORIZATION = "authorization_error"
    VALIDATION = "validation_error"
    POLICY_DENIED = "policy_denied"
    BUDGET_EXCEEDED = "budget_exceeded"
    BUDGET_UNVERIFIABLE = "budget_unverifiable"
    PRICING_UNAVAILABLE = "pricing_unavailable"
    RATE_LIMIT = "rate_limit_error"
    CAPABILITY_UNSUPPORTED = "capability_unsupported"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    PROVIDER_TRANSIENT = "provider_transient_error"
    PROVIDER_TIMEOUT_PRE_DISPATCH = "provider_timeout_pre_dispatch"
    PROVIDER_TIMEOUT_POST_DISPATCH = "provider_timeout_post_dispatch"
    PROVIDER_AUTH = "provider_authentication_error"
    PROVIDER_INVALID_REQUEST = "provider_invalid_request"
    PROVIDER_RATE_LIMIT = "provider_rate_limit"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_UNKNOWN = "provider_unknown_error"
    VAULT_ERROR = "vault_error"
    DATABASE_UNAVAILABLE = "database_unavailable"
    INTERNAL = "internal_error"


class SentinelError(Exception):
    """Base domain exception."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        category: ErrorCategory,
        retryable: bool = False,
        fallback_eligible: bool = False,
        dispatch_confirmed: bool = False,
        details: dict[str, str | int | bool | None] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.category = category
        self.retryable = retryable
        self.fallback_eligible = fallback_eligible
        self.dispatch_confirmed = dispatch_confirmed
        self.details: dict[str, str | int | bool | None] = details or {}


class AuthenticationError(SentinelError):
    def __init__(self, message: str = "Invalid or missing authentication credentials") -> None:
        super().__init__(
            message,
            code="authentication_failed",
            category=ErrorCategory.AUTHENTICATION,
            retryable=False,
            fallback_eligible=False,
        )


class AuthorizationError(SentinelError):
    def __init__(self, message: str = "Insufficient permissions for requested operation") -> None:
        super().__init__(
            message,
            code="authorization_denied",
            category=ErrorCategory.AUTHORIZATION,
            retryable=False,
            fallback_eligible=False,
        )


class ValidationError(SentinelError):
    def __init__(self, message: str, *, code: str = "invalid_request") -> None:
        super().__init__(
            message,
            code=code,
            category=ErrorCategory.VALIDATION,
            retryable=False,
            fallback_eligible=False,
        )


class PolicyDeniedError(SentinelError):
    def __init__(self, message: str, *, code: str = "policy_denied") -> None:
        super().__init__(
            message,
            code=code,
            category=ErrorCategory.POLICY_DENIED,
            retryable=False,
            fallback_eligible=False,
        )


class CapabilityUnsupportedError(SentinelError):
    def __init__(self, message: str, *, code: str = "capability_unsupported") -> None:
        super().__init__(
            message,
            code=code,
            category=ErrorCategory.CAPABILITY_UNSUPPORTED,
            retryable=False,
            fallback_eligible=False,
        )


class PricingUnavailableError(SentinelError):
    def __init__(self, message: str = "Active pricing metadata is unavailable for model") -> None:
        super().__init__(
            message,
            code="pricing_unavailable",
            category=ErrorCategory.PRICING_UNAVAILABLE,
            retryable=False,
            fallback_eligible=False,
        )


class BudgetExceededError(SentinelError):
    """Raised when a budget admission check denies a request. Never triggers fallback."""

    def __init__(
        self,
        message: str = "Request exceeds configured gateway spending budget",
        *,
        budget_id: str | None = None,
        remaining_micro_usd: int | None = None,
        estimated_micro_usd: int | None = None,
    ) -> None:
        super().__init__(
            message,
            code="budget_exceeded",
            category=ErrorCategory.BUDGET_EXCEEDED,
            retryable=False,
            fallback_eligible=False,
            details={
                "budget_id": budget_id,
                "remaining_micro_usd": remaining_micro_usd,
                "estimated_micro_usd": estimated_micro_usd,
            },
        )


class BudgetVerificationError(SentinelError):
    """Raised when budget state cannot be safely verified (fail closed)."""

    def __init__(self, message: str = "Unable to verify budget state; failing closed") -> None:
        super().__init__(
            message,
            code="budget_unverifiable",
            category=ErrorCategory.BUDGET_UNVERIFIABLE,
            retryable=False,
            fallback_eligible=False,
        )


class RateLimitError(SentinelError):
    def __init__(
        self,
        message: str = "Rate limit or concurrency limit exceeded",
        *,
        retry_after_seconds: int = 1,
        limit_type: str = "requests_per_minute",
    ) -> None:
        super().__init__(
            message,
            code="rate_limit_exceeded",
            category=ErrorCategory.RATE_LIMIT,
            retryable=False,
            fallback_eligible=False,
            details={
                "retry_after_seconds": retry_after_seconds,
                "limit_type": limit_type,
            },
        )
        self.retry_after_seconds = retry_after_seconds


class NotFoundError(SentinelError):
    def __init__(self, message: str = "Requested resource not found") -> None:
        super().__init__(
            message,
            code="not_found",
            category=ErrorCategory.NOT_FOUND,
            retryable=False,
            fallback_eligible=False,
        )


class ConflictError(SentinelError):
    def __init__(self, message: str = "Resource conflict") -> None:
        super().__init__(
            message,
            code="conflict",
            category=ErrorCategory.CONFLICT,
            retryable=False,
            fallback_eligible=False,
        )


class VaultError(SentinelError):
    def __init__(self, message: str = "Credential vault operation failed") -> None:
        super().__init__(
            message,
            code="vault_error",
            category=ErrorCategory.VAULT_ERROR,
            retryable=False,
            fallback_eligible=False,
        )


class DatabaseUnavailableError(SentinelError):
    def __init__(
        self,
        message: str = "Database is currently unavailable or locked",
        *,
        reason: str = "unavailable",
    ) -> None:
        super().__init__(
            message,
            code="database_unavailable",
            category=ErrorCategory.DATABASE_UNAVAILABLE,
            retryable=False,
            fallback_eligible=False,
        )
        self.reason = reason


class ProviderError(SentinelError):
    """Normalized error from an upstream LLM provider adapter."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        category: ErrorCategory,
        code: str = "provider_error",
        upstream_status: int | None = None,
        retryable: bool = False,
        fallback_eligible: bool = False,
        dispatch_confirmed: bool = False,
    ) -> None:
        super().__init__(
            message,
            code=code,
            category=category,
            retryable=retryable,
            fallback_eligible=fallback_eligible,
            dispatch_confirmed=dispatch_confirmed,
            details={
                "provider": provider,
                "upstream_status": upstream_status,
                "dispatch_confirmed": dispatch_confirmed,
            },
        )
        self.provider = provider
        self.upstream_status = upstream_status
