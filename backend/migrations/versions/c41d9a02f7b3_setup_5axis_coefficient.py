"""seed SETUP_5AXIS coefficient (MODEL-mode 4/5-axis setup surcharge)

Revision ID: c41d9a02f7b3
Revises: 8b4cd046dc20
Create Date: 2026-11-04 10:40:00.000000

"""
from typing import Sequence, Union
from decimal import Decimal

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c41d9a02f7b3"
down_revision: Union[str, Sequence[str], None] = "8b4cd046dc20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COEFFICIENT = sa.table(
    "coefficients",
    sa.column("coef_type", sa.String(20)),
    sa.column("code", sa.String(30)),
    sa.column("multiplier", sa.Numeric(5, 3)),
    sa.column("description", sa.String(200)),
)


def upgrade() -> None:
    """Идемпотентный сид: множитель наладки 4/5-й оси (MODEL-режим,
    план замены шаблонов на модели, Фаза M2). Отсутствие строки = 1.0."""
    bind = op.get_bind()
    exists = bind.execute(
        sa.text(
            "SELECT 1 FROM coefficients WHERE coef_type = 'SETUP_5AXIS' "
            "AND code = 'DEFAULT'"
        )
    ).first()
    if exists is None:
        op.execute(
            _COEFFICIENT.insert().values(
                coef_type="SETUP_5AXIS",
                code="DEFAULT",
                multiplier=Decimal("1.500"),
                description=(
                    "Наценка наладки: фичи вне главных осей (4/5-я ось "
                    "или синусные тиски), MODEL-режим"
                ),
            )
        )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM coefficients WHERE coef_type = 'SETUP_5AXIS' "
            "AND code = 'DEFAULT'"
        )
    )
