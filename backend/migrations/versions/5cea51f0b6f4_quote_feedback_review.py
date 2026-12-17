"""Статус и ответ поддержки на замечание к КП."""

import sqlalchemy as sa
from alembic import op

revision = "5cea51f0b6f4"
down_revision = "d79c28e6a195"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("quote_feedback") as batch:
        batch.add_column(
            sa.Column("status", sa.String(16), server_default="new", nullable=False)
        )
        batch.add_column(
            sa.Column("review_version", sa.Integer(), server_default="0", nullable=False)
        )
        batch.add_column(sa.Column("reply_message", sa.Text(), nullable=True))
        batch.add_column(sa.Column("reply_author_id", sa.Integer(), nullable=True))
        batch.add_column(
            sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.create_foreign_key(
            "fk_quote_feedback_reply_author", "users", ["reply_author_id"], ["id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("quote_feedback") as batch:
        batch.drop_constraint("fk_quote_feedback_reply_author", type_="foreignkey")
        batch.drop_column("replied_at")
        batch.drop_column("reply_author_id")
        batch.drop_column("reply_message")
        batch.drop_column("review_version")
        batch.drop_column("status")
