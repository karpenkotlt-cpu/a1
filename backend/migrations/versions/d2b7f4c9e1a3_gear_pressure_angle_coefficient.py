"""seed GEAR_PRESSURE_ANGLE coefficient (default gear profile angle)

Revision ID: d2b7f4c9e1a3
Revises: c4d8e2f6a7b1
Create Date: 2026-12-15 14:00:00.000000

"""
from typing import Sequence, Union
from decimal import Decimal

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d2b7f4c9e1a3"
down_revision: Union[str, Sequence[str], None] = "c4d8e2f6a7b1"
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
    """Идемпотентный сид: угол профиля венца по умолчанию, ° (стадия 1
    плана замены шаблонов на модели — оценка параметров венца по сетке).
    Отсутствие строки = 20° (исходный контур по ГОСТ 13755-81)."""
    bind = op.get_bind()
    exists = bind.execute(
        sa.text(
            "SELECT 1 FROM coefficients WHERE coef_type = 'GEAR_PRESSURE_ANGLE' "
            "AND code = 'DEFAULT'"
        )
    ).first()
    if exists is None:
        op.execute(
            _COEFFICIENT.insert().values(
                coef_type="GEAR_PRESSURE_ANGLE",
                code="DEFAULT",
                multiplier=Decimal("20.000"),
                description=(
                    "Угол профиля зуба венца по умолчанию, °: применяется, "
                    "когда чертёж венца не объявлен"
                ),
            )
        )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM coefficients WHERE coef_type = 'GEAR_PRESSURE_ANGLE' "
            "AND code = 'DEFAULT'"
        )
    )
