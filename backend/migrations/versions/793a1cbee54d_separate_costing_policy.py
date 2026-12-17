"""Версии раздельной калькуляции и нормы времени контрольного маршрута."""

import sqlalchemy as sa
from alembic import op

revision = "793a1cbee54d"
down_revision = "6cc3a1e57b04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "work_centers",
        sa.Column("split_cost_profile", sa.JSON(none_as_null=True), nullable=True),
    )
    op.create_table(
        "cost_policies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_table(
        "shaft_cost_norms",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("route_key", sa.String(length=64), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_shaft_cost_norms_route_key", "shaft_cost_norms", ["route_key"])
    with op.batch_alter_table("quotes") as batch:
        batch.alter_column(
            "price_per_part", existing_type=sa.Numeric(12, 2), nullable=True
        )
        batch.alter_column(
            "batch_total_price", existing_type=sa.Numeric(14, 2), nullable=True
        )


def downgrade() -> None:
    with op.batch_alter_table("quotes") as batch:
        batch.alter_column(
            "price_per_part", existing_type=sa.Numeric(12, 2), nullable=False
        )
        batch.alter_column(
            "batch_total_price", existing_type=sa.Numeric(14, 2), nullable=False
        )
    op.drop_index("ix_shaft_cost_norms_route_key", table_name="shaft_cost_norms")
    op.drop_table("shaft_cost_norms")
    op.drop_table("cost_policies")
    op.drop_column("work_centers", "split_cost_profile")
