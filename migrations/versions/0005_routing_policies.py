"""Add routing_policies table.

Revision ID: 0005_routing_policies
Revises: 0004_budgets_and_reservations
Create Date: 2026-12-21 06:24:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_routing_policies"
down_revision: str | Sequence[str] | None = "0004_budgets_and_reservations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "routing_policies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("alias", sa.String(length=128), nullable=False),
        sa.Column("targets_json", sa.Text(), nullable=False),
        sa.Column("max_retries_per_target", sa.Integer(), nullable=False),
        sa.Column("allow_fallback", sa.Boolean(), nullable=False),
        sa.Column("allow_cost_increase_on_fallback", sa.Boolean(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_routing_policies")),
        sa.UniqueConstraint("alias", name=op.f("uq_routing_policies_alias")),
    )
    op.create_index(
        "ix_routing_policies_alias_active",
        "routing_policies",
        ["alias", "is_active"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_routing_policies_alias_active", table_name="routing_policies")
    op.drop_table("routing_policies")
