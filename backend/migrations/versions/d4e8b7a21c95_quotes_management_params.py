"""quotes: management params for Go/No-Go meeting (Stage 3)

target_price_per_unit / margin_pct / rates_snapshot.

Revision ID: d4e8b7a21c95
Revises: a9f3c1d52e07
Create Date: 2026-11-06 07:10:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "d4e8b7a21c95"
down_revision: Union[str, Sequence[str], None] = "a9f3c1d52e07"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "quotes",
        sa.Column("target_price_per_unit", sa.Numeric(12, 2), nullable=True),
    )
    op.add_column(
        "quotes",
        sa.Column(
            "margin_pct",
            sa.Numeric(5, 2),
            nullable=False,
            server_default=sa.text("25.00"),
        ),
    )
    op.add_column("quotes", sa.Column("rates_snapshot", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("quotes", "rates_snapshot")
    op.drop_column("quotes", "margin_pct")
    op.drop_column("quotes", "target_price_per_unit")
