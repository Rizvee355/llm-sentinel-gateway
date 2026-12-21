"""Add custom_providers table for configurable OpenAI-compatible providers.

Revision ID: 0006_custom_providers
Revises: 0005_routing_policies
Create Date: 2026-12-21 08:55:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_custom_providers"
down_revision: str | Sequence[str] | None = "0005_routing_policies"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "custom_providers",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("default_model", sa.String(length=128), nullable=False),
        sa.Column("models_json", sa.Text(), nullable=False),
        sa.Column("custom_headers_json", sa.Text(), nullable=False),
        sa.Column("attribution_json", sa.Text(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("requires_api_key", sa.Boolean(), nullable=False),
        sa.Column("allow_insecure_http", sa.Boolean(), nullable=False),
        sa.Column("allow_private_network", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("supports_streaming", sa.Boolean(), nullable=False),
        sa.Column("supports_usage_reporting", sa.Boolean(), nullable=False),
        sa.Column("supports_model_discovery", sa.Boolean(), nullable=False),
        sa.Column("supports_tools", sa.Boolean(), nullable=False),
        sa.Column("supports_structured_output", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_custom_providers")),
        sa.UniqueConstraint("provider_id", name=op.f("uq_custom_providers_provider_id")),
    )
    op.create_index(
        "ix_custom_providers_enabled",
        "custom_providers",
        ["provider_id", "enabled"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_custom_providers_enabled", table_name="custom_providers")
    op.drop_table("custom_providers")
