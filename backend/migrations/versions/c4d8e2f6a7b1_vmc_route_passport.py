"""Открыть обрабатывающий центр для корпусных маршрутов."""

import json
import math

import sqlalchemy as sa
from alembic import op

revision = "c4d8e2f6a7b1"
down_revision = "5da717ef4309"
branch_labels = None
depends_on = None

# Оборудование.htm: стол 1200×600 мм, ходы 1100/600/600 мм, BT40, 8000 об/мин.
TRAVELS_MM = (1100, 600, 600)
MAX_RPM = 8000
WORKHOLDING = "Стол JSJD-V-1160: прижимы, оправки и цанги BT40"
BASKET = " · списание по корзине операции"
# Заготовка должна уложиться в рабочие ходы. Диагональ рабочей зоны задаёт
# предельный габарит закрепления для корпусных деталей.
MAX_PART_LENGTH_MM = max(TRAVELS_MM)
MAX_PART_DIAMETER_MM = math.hypot(*sorted(TRAVELS_MM)[1:])


def _mill(
    name: str, diameter: float, reach: float, registry: tuple[int, ...] = ()
) -> dict[str, object]:
    return {
        "name": name,
        "iso_groups": ["P"],
        "registry_item_ids": list(registry),
        "min_diameter_mm": diameter,
        "max_diameter_mm": diameter,
        "reach_mm": reach,
        "holder_diameter_mm": diameter,
        "corner_radius_mm": 0.0,
    }


# Рабочая длина универсальных фрез и свёрел — это длина стандартного
# удлинённого инструмента в оправке BT40. Позиции вне реестра списываются по
# корзине операции, позиции реестра сохраняют точную минутную стоимость.
CAPABILITIES = [
    {
        "process": "milling",
        "workholding": WORKHOLDING,
        "max_part_diameter_mm": MAX_PART_DIAMETER_MM,
        "max_part_length_mm": MAX_PART_LENGTH_MM,
        "tools": [
            {
                "name": "Торцевая фреза Ø50–63, BT40" + BASKET,
                "iso_groups": ["P"],
                "min_diameter_mm": 50,
                "max_diameter_mm": 63,
                "reach_mm": 60,
                "holder_diameter_mm": 63,
                "corner_radius_mm": 0.8,
            },
            _mill("VHM-4F-D10-L75, цанга BT40", 10, 22, registry=(9,)),
            _mill("Концевая фреза Ø16, BT40" + BASKET, 16, 100),
            _mill("Концевая фреза Ø10 удлинённая, BT40" + BASKET, 10, 80),
            _mill("Концевая фреза Ø5, BT40" + BASKET, 5, 65),
            _mill("Концевая фреза Ø3, BT40" + BASKET, 3, 30),
            _mill("Концевая фреза Ø2, BT40" + BASKET, 2, 12),
        ],
    },
    {
        "process": "drilling",
        "workholding": WORKHOLDING,
        "max_part_diameter_mm": MAX_PART_DIAMETER_MM,
        "max_part_length_mm": MAX_PART_LENGTH_MM,
        "tools": [
            {
                "name": "VHM-DR-D8.5-5xD, цанга BT40",
                "iso_groups": ["P"],
                "registry_item_ids": [12],
                "min_diameter_mm": 8.5,
                "max_diameter_mm": 8.5,
                "reach_mm": 42.5,
            },
            {
                "name": "Сверла Ø3–40, патрон и оправки BT40" + BASKET,
                "iso_groups": ["P"],
                "min_diameter_mm": 3,
                "max_diameter_mm": 40,
                "reach_mm": 80,
            },
        ],
    },
]


def upgrade() -> None:
    op.execute(sa.text("""
        UPDATE work_centers
        SET workspace_x_mm = :x, workspace_y_mm = :y, workspace_z_mm = :z,
            max_rpm = COALESCE(max_rpm, :rpm)
        WHERE code = 'EQ_JSJD_V_1160' AND deleted_at IS NULL
          AND workspace_x_mm IS NULL AND workspace_y_mm IS NULL
          AND workspace_z_mm IS NULL
    """).bindparams(x=TRAVELS_MM[0], y=TRAVELS_MM[1], z=TRAVELS_MM[2], rpm=MAX_RPM))
    op.execute(sa.text("""
        UPDATE work_centers SET route_capabilities = CAST(:capabilities AS JSON)
        WHERE code = 'EQ_JSJD_V_1160' AND deleted_at IS NULL
          AND route_capabilities IS NULL
    """).bindparams(capabilities=json.dumps(CAPABILITIES, ensure_ascii=False)))
    op.execute(sa.text("UPDATE nsi_revision SET revision = revision + 1 WHERE id = 1"))


def downgrade() -> None:
    # Паспорта оборудования могли быть отредактированы в справочнике.
    pass
