"""Authentication and identity management service."""

from __future__ import annotations

import hmac
import json
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from sentinel.config import Settings
from sentinel.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    DatabaseUnavailableError,
    NotFoundError,
)
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.database.models import GatewayApiKeyModel, GatewayUserModel
from sentinel.infrastructure.logging import get_logger
from sentinel.modules.audit import AuditService
from sentinel.modules.auth.crypto import (
    extract_key_prefix,
    generate_api_key,
    hash_api_key,
    verify_api_key,
)
from sentinel.modules.auth.models import (
    ApiKeyMetadata,
    AuthenticatedPrincipal,
    GatewayUserView,
    IssuedApiKey,
)

DEFAULT_CLIENT_SCOPES: tuple[str, ...] = ("inference:chat", "models:read")

logger = get_logger(__name__)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class AuthService:
    """Manage gateway users, hashed API keys, revocation, and admin authorization."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        audit: AuditService,
    ) -> None:
        self._db = db
        self._settings = settings
        self._audit = audit

    @property
    def _pepper(self) -> str | None:
        if self._settings.api_key_pepper is None:
            return None
        return self._settings.api_key_pepper.get_secret_value()

    def _record_auth_denial_audit(
        self,
        *,
        event_type: str,
        actor_type: str,
        request_id: str | None,
        metadata: dict[str, str],
        actor_id: str | None = None,
    ) -> None:
        """Record a security denial audit event without replacing auth denial on DB failure."""
        try:
            self._audit.record(
                event_type=event_type,
                actor_type=actor_type,
                actor_id=actor_id,
                outcome="denied",
                request_id=request_id,
                metadata=metadata,
            )
        except DatabaseUnavailableError as exc:
            logger.warning(
                "auth_denial_audit_write_failed",
                event_type=event_type,
                actor_type=actor_type,
                request_id=request_id,
                reason=exc.reason,
            )

    def verify_admin_key(self, provided_key: str | None, *, request_id: str | None = None) -> None:
        """Validate administrative key strictly separated from client inference keys."""
        raw_expected = (
            self._settings.admin_api_key.get_secret_value()
            if self._settings.admin_api_key is not None
            else ""
        )
        expected = raw_expected.strip()
        if not expected or "\r" in expected or "\n" in expected:
            self._record_auth_denial_audit(
                event_type="admin.auth.denied",
                actor_type="admin",
                request_id=request_id,
                metadata={"reason": "admin_api_key_not_configured"},
            )
            raise AuthorizationError("Administrative API access is not configured on this instance")

        normalized_provided = provided_key.strip() if provided_key is not None else ""
        if (
            not normalized_provided
            or "\r" in normalized_provided
            or "\n" in normalized_provided
            or not hmac.compare_digest(
                normalized_provided.encode("utf-8"),
                expected.encode("utf-8"),
            )
        ):
            self._record_auth_denial_audit(
                event_type="admin.auth.failed",
                actor_type="admin",
                request_id=request_id,
                metadata={"reason": "invalid_admin_key"},
            )
            raise AuthenticationError("Invalid administrative credentials")

    def create_user(
        self,
        *,
        name: str,
        email: str | None = None,
        request_id: str | None = None,
    ) -> GatewayUserView:
        try:
            with self._db.session() as session:
                user = GatewayUserModel(name=name, email=email, is_active=True)
                session.add(user)
                session.flush()
                self._audit.record(
                    event_type="auth.user.created",
                    actor_type="admin",
                    outcome="success",
                    request_id=request_id,
                    resource_type="gateway_user",
                    resource_id=user.id,
                    metadata={"name": name},
                    session=session,
                )
                return GatewayUserView(
                    id=user.id,
                    name=user.name,
                    email=user.email,
                    is_active=user.is_active,
                    created_at=user.created_at,
                )
        except IntegrityError as exc:
            raise ConflictError("A gateway user with this email already exists") from exc

    def list_users(self) -> list[GatewayUserView]:
        with self._db.session() as session:
            users = session.scalars(
                select(GatewayUserModel).order_by(GatewayUserModel.created_at.desc())
            ).all()
            return [
                GatewayUserView(
                    id=u.id,
                    name=u.name,
                    email=u.email,
                    is_active=u.is_active,
                    created_at=u.created_at,
                )
                for u in users
            ]

    def issue_api_key(
        self,
        *,
        user_id: str,
        name: str,
        scopes: list[str] | None = None,
        allowed_models: list[str] | None = None,
        rate_limit_rpm: int | None = None,
        max_concurrency: int | None = None,
        expires_at: datetime | None = None,
        request_id: str | None = None,
    ) -> IssuedApiKey:
        resolved_scopes = scopes if scopes is not None else list(DEFAULT_CLIENT_SCOPES)
        raw_key, key_prefix = generate_api_key()
        key_hash = hash_api_key(raw_key, pepper=self._pepper)

        with self._db.session() as session:
            user = session.get(GatewayUserModel, user_id)
            if user is None or not user.is_active:
                raise NotFoundError(f"Active gateway user '{user_id}' not found")

            record = GatewayApiKeyModel(
                user_id=user_id,
                name=name,
                key_prefix=key_prefix,
                key_hash=key_hash,
                scopes_json=json.dumps(resolved_scopes),
                allowed_models_json=(
                    json.dumps(allowed_models) if allowed_models is not None else None
                ),
                rate_limit_rpm=rate_limit_rpm,
                max_concurrency=max_concurrency,
                is_revoked=False,
                expires_at=_as_utc(expires_at),
            )
            session.add(record)
            session.flush()
            self._audit.record(
                event_type="auth.api_key.issued",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="gateway_api_key",
                resource_id=record.id,
                metadata={
                    "user_id": user_id,
                    "key_prefix": key_prefix,
                    "scopes": resolved_scopes,
                },
                session=session,
            )
            return IssuedApiKey(metadata=self._to_metadata(record), raw_key=raw_key)

    def revoke_api_key(self, key_id: str, *, request_id: str | None = None) -> ApiKeyMetadata:
        with self._db.session() as session:
            record = session.get(GatewayApiKeyModel, key_id)
            if record is None:
                raise NotFoundError(f"API key '{key_id}' not found")
            if not record.is_revoked:
                record.is_revoked = True
                record.revoked_at = datetime.now(UTC)
            self._audit.record(
                event_type="auth.api_key.revoked",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="gateway_api_key",
                resource_id=record.id,
                metadata={"key_prefix": record.key_prefix},
                session=session,
            )
            return self._to_metadata(record)

    def list_api_keys(self, *, user_id: str | None = None) -> list[ApiKeyMetadata]:
        with self._db.session() as session:
            stmt = select(GatewayApiKeyModel).order_by(GatewayApiKeyModel.created_at.desc())
            if user_id:
                stmt = stmt.where(GatewayApiKeyModel.user_id == user_id)
            rows = session.scalars(stmt).all()
            return [self._to_metadata(row) for row in rows]

    def authenticate_client_key(
        self,
        raw_key: str,
        *,
        required_scope: str | None = None,
        request_id: str | None = None,
    ) -> AuthenticatedPrincipal:
        prefix = extract_key_prefix(raw_key)
        if prefix is None:
            self._record_auth_denial_audit(
                event_type="auth.client.failed",
                actor_type="client",
                request_id=request_id,
                metadata={"reason": "malformed_key_format"},
            )
            raise AuthenticationError("Invalid gateway API key")

        # Step 1: Pure read-only lookup (concurrent reads never block each other under WAL).
        with self._db.session() as session:
            record = session.scalar(
                select(GatewayApiKeyModel).where(GatewayApiKeyModel.key_prefix == prefix)
            )
            user = session.get(GatewayUserModel, record.user_id) if record is not None else None

        if record is None or not verify_api_key(raw_key, record.key_hash, pepper=self._pepper):
            self._record_auth_denial_audit(
                event_type="auth.client.failed",
                actor_type="client",
                request_id=request_id,
                metadata={"reason": "unknown_or_mismatched_key"},
            )
            raise AuthenticationError("Invalid gateway API key")

        if record.is_revoked:
            self._record_auth_denial_audit(
                event_type="auth.client.failed",
                actor_type="client",
                actor_id=record.id,
                request_id=request_id,
                metadata={"reason": "key_revoked", "key_prefix": record.key_prefix},
            )
            raise AuthenticationError("Gateway API key has been revoked")

        now = datetime.now(UTC)
        expires_at = _as_utc(record.expires_at)
        if expires_at is not None and expires_at <= now:
            self._record_auth_denial_audit(
                event_type="auth.client.failed",
                actor_type="client",
                actor_id=record.id,
                request_id=request_id,
                metadata={"reason": "key_expired", "key_prefix": record.key_prefix},
            )
            raise AuthenticationError("Gateway API key has expired")

        if user is None or not user.is_active:
            raise AuthenticationError("Gateway user account is inactive")

        scopes = frozenset(json.loads(record.scopes_json))
        allowed_models = (
            frozenset(json.loads(record.allowed_models_json))
            if record.allowed_models_json is not None
            else None
        )

        principal = AuthenticatedPrincipal(
            api_key_id=record.id,
            user_id=record.user_id,
            key_prefix=record.key_prefix,
            key_name=record.name,
            scopes=scopes,
            allowed_models=allowed_models,
            rate_limit_rpm=record.rate_limit_rpm,
            max_concurrency=record.max_concurrency,
        )

        if required_scope and not principal.has_scope(required_scope):
            self._record_auth_denial_audit(
                event_type="auth.client.forbidden",
                actor_type="client",
                actor_id=record.id,
                request_id=request_id,
                metadata={"required_scope": required_scope},
            )
            raise AuthorizationError(f"API key lacks required scope '{required_scope}'")

        # Step 2: Best-effort update of last_used_at via BEGIN IMMEDIATE (debounced to 1s to
        # avoid write serialization overhead during high-concurrency bursts).
        last_used = _as_utc(record.last_used_at)
        if last_used is None or (now - last_used).total_seconds() >= 1.0:
            try:
                with self._db.immediate_transaction() as write_session:
                    key_row = write_session.get(GatewayApiKeyModel, record.id)
                    if key_row is not None:
                        key_row.last_used_at = now
            except DatabaseUnavailableError:
                return principal

        return principal

    @staticmethod
    def _to_metadata(record: GatewayApiKeyModel) -> ApiKeyMetadata:
        return ApiKeyMetadata(
            id=record.id,
            user_id=record.user_id,
            name=record.name,
            key_prefix=record.key_prefix,
            scopes=json.loads(record.scopes_json),
            allowed_models=(
                json.loads(record.allowed_models_json)
                if record.allowed_models_json is not None
                else None
            ),
            rate_limit_rpm=record.rate_limit_rpm,
            max_concurrency=record.max_concurrency,
            is_revoked=record.is_revoked,
            revoked_at=record.revoked_at,
            expires_at=record.expires_at,
            last_used_at=record.last_used_at,
            created_at=record.created_at,
        )
