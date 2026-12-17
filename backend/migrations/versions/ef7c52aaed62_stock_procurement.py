"""Длины, расценки и поставщики круглого проката."""

import sqlalchemy as sa
from alembic import op

revision = "ef7c52aaed62"
down_revision = "472ba149f4bc"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "material_assortment",
        sa.Column("procurement", sa.JSON(none_as_null=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("material_assortment", "procurement")
