"""Add pricing_versions and usage_records tables.

Revision ID: 0003_usage_and_pricing
Revises: 0002_auth_and_credentials
Create Date: 2026-12-21 06:05:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_usage_and_pricing"
down_revision: str | Sequence[str] | None = "0002_auth_and_credentials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pricing_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("input_price_per_million_micro_usd", sa.Integer(), nullable=False),
        sa.Column("output_price_per_million_micro_usd", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=512), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pricing_versions")),
        sa.UniqueConstraint(
            "provider",
            "model_id",
            "version",
            name="uq_pricing_versions_provider_model_ver",
        ),
    )
    op.create_index(
        "ix_pricing_versions_lookup",
        "pricing_versions",
        ["provider", "model_id", "is_active"],
        unique=False,
    )

    op.create_table(
        "usage_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("api_key_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=False),
        sa.Column("pricing_version_id", sa.String(length=36), nullable=True),
        sa.Column("reservation_id", sa.String(length=36), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("billing_certainty", sa.String(length=32), nullable=False),
        sa.Column("estimated_input_tokens", sa.Integer(), nullable=False),
        sa.Column("estimated_output_tokens", sa.Integer(), nullable=False),
        sa.Column("estimated_cost_micro_usd", sa.Integer(), nullable=False),
        sa.Column("reserved_cost_micro_usd", sa.Integer(), nullable=False),
        sa.Column("reported_prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("reported_completion_tokens", sa.Integer(), nullable=True),
        sa.Column("reported_total_tokens", sa.Integer(), nullable=True),
        sa.Column("reconciled_cost_micro_usd", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("attempts_count", sa.Integer(), nullable=False),
        sa.Column("routing_decision_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["gateway_users.id"],
            name=op.f("fk_usage_records_user_id_gateway_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["gateway_api_keys.id"],
            name=op.f("fk_usage_records_api_key_id_gateway_api_keys"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["pricing_version_id"],
            ["pricing_versions.id"],
            name=op.f("fk_usage_records_pricing_version_id_pricing_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_records")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_usage_records_idempotency_key")),
    )
    op.create_index("ix_usage_records_created_at", "usage_records", ["created_at"], unique=False)
    op.create_index(
        "ix_usage_records_user_created", "usage_records", ["user_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_usage_records_key_created", "usage_records", ["api_key_id", "created_at"], unique=False
    )
    op.create_index("ix_usage_records_request_id", "usage_records", ["request_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_usage_records_request_id", table_name="usage_records")
    op.drop_index("ix_usage_records_key_created", table_name="usage_records")
    op.drop_index("ix_usage_records_user_created", table_name="usage_records")
    op.drop_index("ix_usage_records_created_at", table_name="usage_records")
    op.drop_table("usage_records")
    op.drop_index("ix_pricing_versions_lookup", table_name="pricing_versions")
    op.drop_table("pricing_versions")
