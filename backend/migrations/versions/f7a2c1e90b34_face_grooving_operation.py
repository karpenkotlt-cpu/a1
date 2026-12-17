"""seed TURN_CNC_FACE_GROOVE operation + ISO P rate (face grooving/trepanning)

Revision ID: f7a2c1e90b34
Revises: d4e8b7a21c95
Create Date: 2026-11-15 15:30:00.000000

«Честность маршрута», Этап 2: глубокие кольцевые торцевые выточки
(ступица↔обод) классифицируются как торцевая канавочная выборка —
операция регистрируется в справочнике. Ставки ISO P — копия токарной
ЧПУ (решение пользователя; технолог правит на /rates). Информационный
маршрут: costing-контракт не затронут.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f7a2c1e90b34"
down_revision: Union[str, Sequence[str], None] = "d4e8b7a21c95"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OPERATION_CODE = "TURN_CNC_FACE_GROOVE"


def upgrade() -> None:
    bind = op.get_bind()
    exists = bind.execute(
        sa.text(f"SELECT 1 FROM operations WHERE code = '{_OPERATION_CODE}'")
    ).first()
    if exists is not None:
        return
    op.execute(
        sa.text(
            f"INSERT INTO operations "
            f"(code, name, operation_type, work_center_group, "
            f"min_tool_diameter_mm, setup_time_base_min, "
            f"created_at, updated_at) VALUES "
            f"('{_OPERATION_CODE}', "
            f"'Токарная ЧПУ: торцевая канавочная выборка (трепанация)', "
            f"'TURNING', 'TURNING_CNC', 4.0, 40.0, now(), now())"
        )
    )
    op_id = bind.execute(
        sa.text(f"SELECT id FROM operations WHERE code = '{_OPERATION_CODE}'")
    ).scalar_one()
    op.execute(
        sa.text(
            f"INSERT INTO operation_performance_rates "
            f"(operation_id, material_iso_group, q_rough_cm3_min, "
            f"s_finish_dm2_min, created_at, updated_at) VALUES "
            f"({op_id}, 'P', 48.000, 3.800, now(), now())"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    op_id = bind.execute(
        sa.text(f"SELECT id FROM operations WHERE code = '{_OPERATION_CODE}'")
    ).scalar()
    if op_id is not None:
        op.execute(
            sa.text(
                f"DELETE FROM operation_performance_rates "
                f"WHERE operation_id = {op_id}"
            )
        )
        op.execute(sa.text(f"DELETE FROM operations WHERE id = {op_id}"))
