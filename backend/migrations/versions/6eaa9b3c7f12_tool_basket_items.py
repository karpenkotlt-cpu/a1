"""Позиции инструментальных корзин."""

import sqlalchemy as sa
from alembic import op

revision = "6eaa9b3c7f12"
down_revision = "ef7c52aaed62"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tool_baskets", sa.Column("items", sa.JSON(none_as_null=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("tool_baskets", "items")
