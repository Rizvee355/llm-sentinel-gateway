"""SQLAlchemy ORM models for LLM Sentinel Gateway."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.infrastructure.database.base import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _uuid() -> str:
    return str(uuid4())


class AuditEventModel(Base):
    """Immutable security and operational audit trail.

    Never stores raw credentials, API keys, or unredacted prompt payloads.
    """

    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    __table_args__ = (
        Index("ix_audit_events_created_at", "created_at"),
        Index("ix_audit_events_event_type", "event_type"),
        Index("ix_audit_events_request_id", "request_id"),
    )


class GatewayUserModel(Base):
    """Logical user/application identity owning gateway API keys and user-scoped budgets."""

    __tablename__ = "gateway_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class GatewayApiKeyModel(Base):
    """Client API key metadata and irreversible cryptographic hash.

    Raw API keys are shown exactly once at issuance and never persisted.
    """

    __tablename__ = "gateway_api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("gateway_users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), nullable=False, unique=True)
    key_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    scopes_json: Mapped[str] = mapped_column(Text, nullable=False, default='["inference:chat"]')
    allowed_models_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    rate_limit_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_concurrency: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        Index("ix_gateway_api_keys_user_id", "user_id"),
        Index("ix_gateway_api_keys_key_prefix", "key_prefix"),
    )


class ProviderCredentialModel(Base):
    """Encrypted provider credentials stored only when opt-in vault mode is active.

    Contains ciphertext and non-secret envelope metadata only; never plaintext.
    """

    __tablename__ = "provider_credentials"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    key_version: Mapped[str] = mapped_column(String(32), nullable=False)
    nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    ciphertext_b64: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        UniqueConstraint("provider", "label", name="uq_provider_credentials_provider_label"),
        Index("ix_provider_credentials_provider", "provider"),
    )


class PricingVersionModel(Base):
    """Immutable versioned model pricing records with provenance and effective timestamps.

    Updating a model's price creates a new version row rather than mutating history,
    preserving exact historical reconciliation for prior usage records.
    All prices are integer micro-USD per 1,000,000 tokens (1 USD = 1_000_000 micro-USD).
    """

    __tablename__ = "pricing_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="per_1m_tokens")
    input_price_per_million_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False)
    output_price_per_million_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(512), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "provider", "model_id", "version", name="uq_pricing_versions_provider_model_ver"
        ),
        Index("ix_pricing_versions_lookup", "provider", "model_id", "is_active"),
    )


class UsageRecordModel(Base):
    """Auditable ledger separating estimate, reservation, reported usage, and reconciled cost."""

    __tablename__ = "usage_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("gateway_users.id", ondelete="RESTRICT"), nullable=False
    )
    api_key_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("gateway_api_keys.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    pricing_version_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("pricing_versions.id", ondelete="RESTRICT"), nullable=True
    )
    reservation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    billing_certainty: Mapped[str] = mapped_column(String(32), nullable=False)
    estimated_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reported_prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reported_completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reported_total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reconciled_cost_micro_usd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    routing_decision_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        Index("ix_usage_records_created_at", "created_at"),
        Index("ix_usage_records_user_created", "user_id", "created_at"),
        Index("ix_usage_records_key_created", "api_key_id", "created_at"),
        Index("ix_usage_records_request_id", "request_id"),
    )


class BudgetModel(Base):
    """Gateway-side spending policy enforcing fixed-precision micro-USD admission ceilings."""

    __tablename__ = "budgets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)  # global | user | api_key
    scope_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    period: Mapped[str] = mapped_column(String(16), nullable=False)  # daily | monthly | per_request
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    reset_timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    limit_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (Index("ix_budgets_scope_active", "scope", "scope_id", "is_active"),)


class BudgetReservationModel(Base):
    """Atomic pre-dispatch budget reservation with idempotent settlement and conservative holds."""

    __tablename__ = "budget_reservations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("gateway_users.id", ondelete="RESTRICT"), nullable=False
    )
    api_key_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("gateway_api_keys.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    pricing_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("pricing_versions.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="reserved"
    )  # reserved | settled | released | unknown_outcome
    estimated_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False)
    reserved_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False)
    settled_cost_micro_usd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effective_charged_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_budget_reservations_status_created", "status", "created_at"),
        Index("ix_budget_reservations_user_created", "user_id", "created_at"),
        Index("ix_budget_reservations_key_created", "api_key_id", "created_at"),
        Index("ix_budget_reservations_request_id", "request_id"),
    )


class RoutingPolicyModel(Base):
    """Deterministic ordered provider/model routing policy and fallback rules."""

    __tablename__ = "routing_policies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    alias: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    targets_json: Mapped[str] = mapped_column(Text, nullable=False)
    max_retries_per_target: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    allow_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    allow_cost_increase_on_fallback: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    timeout_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (Index("ix_routing_policies_alias_active", "alias", "is_active"),)


class CustomProviderModel(Base):
    """Operator-configured custom OpenAI-compatible provider metadata (never stores API keys)."""

    __tablename__ = "custom_providers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    default_model: Mapped[str] = mapped_column(String(128), nullable=False)
    models_json: Mapped[str] = mapped_column(Text, nullable=False)
    custom_headers_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    attribution_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    requires_api_key: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    allow_insecure_http: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allow_private_network: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_usage_reporting: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_model_discovery: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_tools: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    supports_structured_output: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (Index("ix_custom_providers_enabled", "provider_id", "enabled"),)
