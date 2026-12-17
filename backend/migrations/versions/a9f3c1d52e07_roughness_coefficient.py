"""seed ROUGHNESS coefficient (finish pass surcharge at Ra <= 1.6, Stage 2)

Revision ID: a9f3c1d52e07
Revises: c41d9a02f7b3
Create Date: 2026-11-06 06:20:00.000000

"""

from decimal import Decimal
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "a9f3c1d52e07"
down_revision: Union[str, Sequence[str], None] = "b9d21e4f6a35"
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
    """Идемпотентный сид: повышающий коэффициент чистового прохода при
    шероховатости Ra <= 1.6 (Этап 2 ТЭО/Go-No-Go). Отсутствие строки = 1.0."""
    bind = op.get_bind()
    exists = bind.execute(
        sa.text(
            "SELECT 1 FROM coefficients WHERE coef_type = 'ROUGHNESS' "
            "AND code = 'DEFAULT'"
        )
    ).first()
    if exists is None:
        op.execute(
            _COEFFICIENT.insert().values(
                coef_type="ROUGHNESS",
                code="DEFAULT",
                multiplier=Decimal("1.300"),
                description=(
                    "Повышающий коэффициент чистового прохода при "
                    "шероховатости Ra <= 1.6 (многопроходная доводка)"
                ),
            )
        )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM coefficients WHERE coef_type = 'ROUGHNESS' "
            "AND code = 'DEFAULT'"
        )
    )
