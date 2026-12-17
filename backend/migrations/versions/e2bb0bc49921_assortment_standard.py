"""Стандарт профиля в сортаменте материалов."""

import sqlalchemy as sa
from alembic import op

revision = "e2bb0bc49921"
down_revision = "c2a72cc145f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "material_assortment", sa.Column("standard", sa.String(80), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("material_assortment", "standard")
