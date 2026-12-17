"""Брони станочных окон по сохранённым КП."""

import sqlalchemy as sa
from alembic import op

revision = "d79c28e6a195"
down_revision = "56919f8b3c82"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "quote_calendar_bookings",
        sa.Column(
            "quote_id", sa.Integer(), sa.ForeignKey("quotes.id"), primary_key=True
        ),
        sa.Column("version", sa.Uuid(), nullable=False, unique=True),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("report_version", sa.String(64), nullable=False),
        sa.Column("plan_snapshot", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
    )
    with op.batch_alter_table("work_center_calendar") as batch:
        batch.add_column(sa.Column("booked_quote_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_center_calendar_booking",
            "quote_calendar_bookings",
            ["booked_quote_id"],
            ["quote_id"],
            ondelete="CASCADE",
        )
        batch.create_check_constraint(
            "ck_center_calendar_booking_kind",
            "booked_quote_id IS NULL OR kind = 'occupied'",
        )
        batch.create_index("ix_center_calendar_booked_quote", ["booked_quote_id"])


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM work_center_calendar WHERE booked_quote_id IS NOT NULL")
    )
    with op.batch_alter_table("work_center_calendar") as batch:
        batch.drop_index("ix_center_calendar_booked_quote")
        batch.drop_constraint("ck_center_calendar_booking_kind", type_="check")
        batch.drop_constraint("fk_center_calendar_booking", type_="foreignkey")
        batch.drop_column("booked_quote_id")
    op.drop_table("quote_calendar_bookings")
