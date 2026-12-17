"""Смены и занятость рабочих центров."""

import sqlalchemy as sa
from alembic import op

revision = "56919f8b3c82"
down_revision = "6eaa9b3c7f12"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_center_calendar",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "work_center_id",
            sa.Integer(),
            sa.ForeignKey("work_centers.id"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("label", sa.String(160), nullable=True),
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
        sa.CheckConstraint("ends_at > starts_at", name="ck_center_calendar_time"),
        sa.CheckConstraint(
            "kind in ('shift', 'occupied')", name="ck_center_calendar_kind"
        ),
    )
    op.create_index(
        "ix_center_calendar_start",
        "work_center_calendar",
        ["work_center_id", "starts_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_center_calendar_start", table_name="work_center_calendar")
    op.drop_table("work_center_calendar")
