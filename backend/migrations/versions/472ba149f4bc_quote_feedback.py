"""Замечания к версиям сохранённых расчётов."""

import sqlalchemy as sa
from alembic import op

revision = "472ba149f4bc"
down_revision = "e2bb0bc49921"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "quote_feedback",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "quote_id",
            sa.Integer(),
            sa.ForeignKey("quotes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("report_version", sa.String(64), nullable=False),
        sa.Column("section", sa.String(24), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "quote_id",
            "author_id",
            "submission_id",
            name="uq_quote_feedback_submission",
        ),
    )


def downgrade() -> None:
    op.drop_table("quote_feedback")
