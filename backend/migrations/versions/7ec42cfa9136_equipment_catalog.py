"""Import the equipment workbook into the work center catalog."""

from decimal import Decimal

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import insert

revision = "7ec42cfa9136"
down_revision = "51c9f11337a4"
branch_labels = None
depends_on = None

# Оборудование.files/sheet002.htm, в порядке строк. Ссылки «То же» раскрыты.
TAPPING_SPECIFICATIONS = "M3–M16, 0,6–1 кВт, 220 В, до 300 об/мин"
DK7763_SPECIFICATIONS = (
    "Ход X/Y/Z 630/800/300 мм, проволока Ø0,12–0,25 мм, заготовка до 300 кг, "
    "2 кВт, точность 0,015 мм, 100–180 мм²/мин, Ra 0,8–2,5"
)
DK7763_RELIABILITY = "Подтверждено, у поставщиков есть расхождения"

EQUIPMENT = (
    (
        "EQ_HBS_320", "Ленточнопильный Realrez HBS 320", "BANDSAW", "Отрезной",
        "Круг до Ø260 мм, прямоугольник 320×160 мм, угол 0–60°, 1,5 кВт, "
        "400 В, полотно 44/88 м/мин (Realrez)",
        "Подтверждено", {},
    ),
    (
        "EQ_BMT55_GC", "Зубофрезерный блок ВМТ55-GC", "GEAR_CUTTING_ATTACHMENT",
        "Приводной блок для револьвера",
        "Хвостовик BMT55, фреза до Ø70×70 мм, вал Ø22 мм, до 1500 об/мин, "
        "передача 2:1, угол ±20° (zadelrf)",
        "Подтверждено", {"max_rpm": 1500, "is_active": False},
    ),
    (
        "EQ_ZU52", "Зубофрезерный станок ЗУ52", "GEAR_CUTTING", "Зубофрезерный",
        "Ориентир по 5К32: колесо до Ø800 мм, модуль до 10 мм (nova-m)",
        "Ориентир, нужен паспорт", {},
    ),
    (
        "EQ_JSJD_V_1160", "Обрабатывающий центр JSJD-V-1160", "MILLING_3AXIS",
        "Вертикальный ОЦ",
        "Стол 1200×600 мм, ход 1100/600/600 мм, BT40, 8000 об/мин, 11/15 кВт, "
        "магазин 24 инструмента, точность ±0,008 мм, масса около 6900 кг",
        "Аналог VMC1160", {},
    ),
    (
        "EQ_CK6150V", "Токарный ЧПУ CK6150V", "TURNING_CNC", "Токарный с ЧПУ",
        "Ø над станиной 500 мм, над суппортом 250 мм, ход X 300 мм, "
        "Z 1000/1500/2000 мм, шпиндель 7,5 кВт, всего 11 кВт",
        "Подтверждено",
        {
            "workspace_x_mm": Decimal("300"),
            "max_turning_diameter_mm": Decimal("500"),
            "spindle_power_kw": Decimal("7.5"),
        },
    ),
    (
        "EQ_DK7763_LNR", "Электроэрозионный DK7763 ЛНР", "WEDM", "Проволочно-вырезной",
        DK7763_SPECIFICATIONS, DK7763_RELIABILITY, {},
    ),
    *(
        (
            f"EQ_TAPPING_M3_M16_{number:02}", "Резьбонарезной M3–M16 со столом",
            "TAPPING", "Электрический манипулятор", TAPPING_SPECIFICATIONS,
            "Аналоги", {},
        )
        for number in (1, 2, 3)
    ),
    (
        "EQ_DK7763", "Электроэрозионный DK7763", "WEDM", "Проволочно-вырезной",
        DK7763_SPECIFICATIONS, DK7763_RELIABILITY, {},
    ),
    (
        "EQ_FIND_TL3S", "Токарный ЧПУ FIND TL3S (GSK988TDi)", "TURNING_CNC",
        "Токарный с приводным инструментом",
        "Револьвер 8 позиций. В перечне указано 5-axis и 2+2 приводных инструмента. "
        "По аналогу CK46D-8 приводной инструмент 4 торцевых + 4 боковых, ER20 "
        "(vsestanky).",
        "Ориентир, нужен паспорт", {},
    ),
    (
        "EQ_Z5045C_1", "Сверлильный Z5045C/1", "DRILLING", "Вертикально-сверлильный",
        "Сверление до Ø45 мм, ход шпинделя 130 мм, 80–1250 об/мин, MT4, "
        "стол 700×180 мм, 1,5 кВт",
        "Подтверждено", {"max_rpm": 1250},
    ),
    (
        "EQ_CA6240", "Токарно-винторезный CA6240", "TURNING_CONVENTIONAL",
        "Универсальный токарный",
        "Ø над станиной 400 мм, 10–1400 об/мин (24 скорости), 7,5 кВт",
        "Подтверждено",
        {"max_turning_diameter_mm": Decimal("400"), "max_rpm": 1400},
    ),
    (
        "EQ_DD703", "Электроэрозионный сверлильный DD703", "EDM_DRILLING",
        "«Супердрель» с ЧПУ", "Скорость 30–60 мм глубины в минуту, масса 800 кг",
        "Частично", {},
    ),
    (
        "EQ_DK7735", "Электроэрозионный MetalTec DK7735M (DK7735)", "WEDM",
        "Проволочно-вырезной многопроходный",
        "Ход X/Y 350×450 мм, стол 740×470 мм, Z 400 мм, конусность ±6°/80 мм, "
        "2,7 кВт, масса 1100 кг, точность 0,015 мм",
        "Подтверждено",
        {
            "workspace_x_mm": Decimal("350"),
            "workspace_y_mm": Decimal("450"),
            "workspace_z_mm": Decimal("400"),
        },
    ),
)

centers = sa.table(
    "work_centers",
    sa.column("code", sa.String),
    sa.column("name", sa.String),
    sa.column("machine_type", sa.String),
    sa.column("group_code", sa.String),
    sa.column("equipment_type", sa.String),
    sa.column("specifications", sa.Text),
    sa.column("data_reliability", sa.String),
    sa.column("base_setup_time_min", sa.Numeric),
    sa.column("is_active", sa.Boolean),
    sa.column("max_rpm", sa.Integer),
    sa.column("max_turning_diameter_mm", sa.Numeric),
    sa.column("spindle_power_kw", sa.Numeric),
    sa.column("workspace_x_mm", sa.Numeric),
    sa.column("workspace_y_mm", sa.Numeric),
    sa.column("workspace_z_mm", sa.Numeric),
)


def upgrade() -> None:
    op.add_column("work_centers", sa.Column("equipment_type", sa.String(120)))
    op.add_column("work_centers", sa.Column("specifications", sa.Text()))
    op.add_column("work_centers", sa.Column("data_reliability", sa.String(200)))
    op.add_column("work_centers", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    for code, name, machine_type, equipment_type, specs, reliability, fields in EQUIPMENT:
        values = {"is_active": True, **fields}
        op.execute(
            insert(centers)
            .values(
                code=code, name=name, machine_type=machine_type,
                group_code=("TURNING_MANUAL" if machine_type == "TURNING_CONVENTIONAL"
                            else machine_type),
                equipment_type=equipment_type, specifications=specs,
                data_reliability=reliability, base_setup_time_min=0, **values,
            )
            .on_conflict_do_nothing(index_elements=[centers.c.code])
        )
    op.execute(sa.text("UPDATE nsi_revision SET revision = revision + 1 WHERE id = 1"))


def downgrade() -> None:
    # Сохраняем рабочие центры и ссылки календаря при откате схемы.
    for current, legacy in (
        ("GEAR_CUTTING_ATTACHMENT", "GEAR_CUTTING"),
        ("TAPPING", "DRILLING"),
        ("EDM_DRILLING", "DRILLING"),
    ):
        op.execute(
            centers.update().where(centers.c.machine_type == current)
            .values(machine_type=legacy, is_active=False)
        )
    for column in ("deleted_at", "data_reliability", "specifications", "equipment_type"):
        op.drop_column("work_centers", column)
