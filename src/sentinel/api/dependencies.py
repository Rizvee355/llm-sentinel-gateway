"""FastAPI dependency wiring for separated client and admin authentication."""

from __future__ import annotations

from collections.abc import Callable

import structlog
from fastapi import Depends, Header, Request

from sentinel.core.exceptions import AuthenticationError
from sentinel.modules.auth import AuthenticatedPrincipal, AuthService


def get_request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def get_auth_service(request: Request) -> AuthService:
    return request.app.state.auth_service


def require_admin(
    request: Request,
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    auth_service: AuthService = Depends(get_auth_service),
) -> None:
    """Enforce dedicated administrative authentication strictly separate from client API keys."""
    auth_service.verify_admin_key(x_admin_key, request_id=get_request_id(request))


def require_client_scope(scope: str) -> Callable[..., AuthenticatedPrincipal]:
    """Dependency factory authenticating Bearer gateway API keys and verifying scope."""

    def _dependency(
        request: Request,
        authorization: str | None = Header(default=None, alias="Authorization"),
        auth_service: AuthService = Depends(get_auth_service),
    ) -> AuthenticatedPrincipal:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise AuthenticationError("Missing or malformed Bearer authorization header")
        raw_key = authorization[7:].strip()
        if not raw_key:
            raise AuthenticationError("Missing Bearer API key")
        principal = auth_service.authenticate_client_key(
            raw_key,
            required_scope=scope,
            request_id=get_request_id(request),
        )
        structlog.contextvars.bind_contextvars(
            api_key_id=principal.api_key_id,
            user_id=principal.user_id,
        )
        return principal

    return _dependency


def require_anthropic_client_scope(scope: str) -> Callable[..., AuthenticatedPrincipal]:
    """Authenticate Anthropic-style x-api-key or Bearer gateway API key and verify scope."""

    def _dependency(
        request: Request,
        x_api_key: str | None = Header(default=None, alias="x-api-key"),
        authorization: str | None = Header(default=None, alias="Authorization"),
        auth_service: AuthService = Depends(get_auth_service),
    ) -> AuthenticatedPrincipal:
        raw_key: str | None = None
        if x_api_key and x_api_key.strip():
            raw_key = x_api_key.strip()
        elif authorization and authorization.lower().startswith("bearer "):
            raw_key = authorization[7:].strip()

        if not raw_key:
            raise AuthenticationError(
                "Missing gateway API key (provide 'x-api-key' or 'Authorization: Bearer')"
            )
        principal = auth_service.authenticate_client_key(
            raw_key,
            required_scope=scope,
            request_id=get_request_id(request),
        )
        structlog.contextvars.bind_contextvars(
            api_key_id=principal.api_key_id,
            user_id=principal.user_id,
        )
        return principal

    return _dependency
