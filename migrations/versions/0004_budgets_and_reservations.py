"""Add budgets and budget_reservations tables.

Revision ID: 0004_budgets_and_reservations
Revises: 0003_usage_and_pricing
Create Date: 2026-12-21 06:12:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_budgets_and_reservations"
down_revision: str | Sequence[str] | None = "0003_usage_and_pricing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "budgets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.String(length=36), nullable=True),
        sa.Column("period", sa.String(length=16), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("reset_timezone", sa.String(length=64), nullable=False),
        sa.Column("limit_micro_usd", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_budgets")),
    )
    op.create_index(
        "ix_budgets_scope_active", "budgets", ["scope", "scope_id", "is_active"], unique=False
    )

    op.create_table(
        "budget_reservations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("api_key_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=False),
        sa.Column("pricing_version_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("estimated_cost_micro_usd", sa.Integer(), nullable=False),
        sa.Column("reserved_cost_micro_usd", sa.Integer(), nullable=False),
        sa.Column("settled_cost_micro_usd", sa.Integer(), nullable=True),
        sa.Column("effective_charged_micro_usd", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["gateway_users.id"],
            name=op.f("fk_budget_reservations_user_id_gateway_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["gateway_api_keys.id"],
            name=op.f("fk_budget_reservations_api_key_id_gateway_api_keys"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["pricing_version_id"],
            ["pricing_versions.id"],
            name=op.f("fk_budget_reservations_pricing_version_id_pricing_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_budget_reservations")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_budget_reservations_idempotency_key")),
    )
    op.create_index(
        "ix_budget_reservations_status_created",
        "budget_reservations",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_budget_reservations_user_created",
        "budget_reservations",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_budget_reservations_key_created",
        "budget_reservations",
        ["api_key_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_budget_reservations_request_id", "budget_reservations", ["request_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_budget_reservations_request_id", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_key_created", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_user_created", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_status_created", table_name="budget_reservations")
    op.drop_table("budget_reservations")
    op.drop_index("ix_budgets_scope_active", table_name="budgets")
    op.drop_table("budgets")
