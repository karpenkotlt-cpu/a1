"""Учёт сохранённых КП на пробном тарифе."""

import sqlalchemy as sa
from alembic import op

revision = "e0b28b96af15"
down_revision = "5cea51f0b6f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "billing_trial_usage",
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column("quotes_used", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.CheckConstraint("quotes_used >= 0", name="ck_billing_trial_quotes_used"),
    )


def downgrade() -> None:
    op.drop_table("billing_trial_usage")
