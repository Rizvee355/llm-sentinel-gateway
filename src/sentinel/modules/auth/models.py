"""Authentication domain models and principal representation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class GatewayUserView:
    id: str
    name: str
    email: str | None
    is_active: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    """Authenticated client API-key identity bound to an inference request."""

    api_key_id: str
    user_id: str
    key_prefix: str
    key_name: str
    scopes: frozenset[str]
    allowed_models: frozenset[str] | None
    rate_limit_rpm: int | None
    max_concurrency: int | None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes or "*" in self.scopes

    def is_model_allowed(self, model_id: str) -> bool:
        if self.allowed_models is None:
            return True
        return model_id in self.allowed_models or "*" in self.allowed_models


@dataclass(frozen=True, slots=True)
class ApiKeyMetadata:
    id: str
    user_id: str
    name: str
    key_prefix: str
    scopes: list[str]
    allowed_models: list[str] | None
    rate_limit_rpm: int | None
    max_concurrency: int | None
    is_revoked: bool
    revoked_at: datetime | None
    expires_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class IssuedApiKey:
    """Returned ONCE when issuing a new gateway API key. Never persisted."""

    metadata: ApiKeyMetadata
    raw_key: str
