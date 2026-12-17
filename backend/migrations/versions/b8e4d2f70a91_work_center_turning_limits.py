"""work_centers.max_turning_diameter_mm + seed turning limits

Revision ID: b8e4d2f70a91
Revises: f7a2c1e90b34
Create Date: 2026-11-15 16:10:00.000000

«Честность маршрута», Этап 3: габаритные лимиты оборудования. Поле
проходного Ø токарных станков (патрон/станина) — заготовка больше
лимита не назначается на станок; значения сида — дефолты для правки
технологом на /rates (как решено по face_grooving).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b8e4d2f70a91"
down_revision: Union[str, Sequence[str], None] = "f7a2c1e90b34"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Дефолтные проходные Ø (мм): правит технолог на /rates
_SEEDS: dict[str, str] = {
    "TURN_CNC_01": "320.0",
    "TURN_MANUAL_01": "250.0",
}


def upgrade() -> None:
    op.add_column(
        "work_centers",
        sa.Column("max_turning_diameter_mm", sa.Numeric(8, 1), nullable=True),
    )
    for code, diameter in _SEEDS.items():
        op.execute(
            sa.text(
                f"UPDATE work_centers SET max_turning_diameter_mm = {diameter} "
                f"WHERE code = '{code}' AND max_turning_diameter_mm IS NULL"
            )
        )


def downgrade() -> None:
    op.drop_column("work_centers", "max_turning_diameter_mm")
