"""Режимы и основное время переходов по данным пакета ADEM90."""

import math
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.adem90.compare import number, table_named
from app.adem90.passports import PASSPORT_SOURCE, MachinePassport, Series, parse_series
from app.adem90.ref_tables import GRINDING_DIR, RefTable
from app.adem90.turning import TurningDataError, choice_digit_from_table, find_diskr
from app.domain.dto.adem90 import (
    AdemCuttingRequestDTO,
    AdemDrillingRequestDTO,
    AdemGrindingRequestDTO,
    AdemMachiningCaseDTO,
    AdemMillingRequestDTO,
    AdemModeValuesDTO,
    AdemTabularCorrectionDTO,
)

Row = Mapping[str, Any]
Rows = Sequence[Row]
PI = Decimal(str(math.pi))
TIME_SOURCE = "ADEM · 00000007.alg"
PLUNGE_SOURCE = "ADEM · ALG_RR_SHLIF/Raschet_VidShlif_1.alg"
DRILL_OPERATIONS = {"drill": 1, "countersink": 2, "ream": 3}


class MachiningDataError(ValueError):
    """Геометрия, единица или справочная строка требуют уточнения."""


def _positive(row: Row, column: str) -> Decimal:
    value = number(row.get(column))
    if value is None or value <= 0:
        raise MachiningDataError(
            f"В строке нормы отсутствует положительное значение {column}."
        )
    return value


def _boundary(
    rows: Rows, column: str, target: Decimal, *, cap: bool = False
) -> list[Row]:
    candidates = [
        (value, row) for row in rows if (value := number(row.get(column))) is not None
    ]
    selected = min((value for value, _ in candidates if value >= target), default=None)
    if selected is None and cap:
        selected = max((value for value, _ in candidates), default=None)
    return [row for value, row in candidates if value == selected]


def _coefficient(rows: Rows, name: str, table: str) -> AdemTabularCorrectionDTO:
    if not rows:
        raise MachiningDataError(
            f"Для заданных условий нет поправки «{name}» в {table}."
        )
    row = min(rows, key=lambda item: int(item["kod_id"]))
    return AdemTabularCorrectionDTO(
        name=name,
        value=_positive(row, "koeff"),
        source=f"ADEM · rerez_tabl.mdb · {table} · KOD_ID {row['kod_id']}",
    )


def cutting_table_names(kind: str) -> tuple[str, ...]:
    family = "drill" if kind == "drilling" else "frez"
    return (
        f"rerez_{family}",
        *(
            f"poprav_koef_{family}_{suffix}"
            for suffix in (
                "mat",
                "mat_instr",
                "period_instr",
            )
        ),
    )


def _corrections(
    request: AdemCuttingRequestDTO, tables: Mapping[str, Rows], names: tuple[str, ...]
) -> list[AdemTabularCorrectionDTO]:
    _, material, tool, life = names
    grade = request.tool_material.strip().upper()
    tool_rows = table_named(tables, tool)
    matches = [row for row in tool_rows if str(row.get("mat_instr")).upper() == grade]
    if not matches:
        prefix = grade[:2] if grade[:2] in {"ВК", "ТК", "МС", "СТ", "МТ"} else grade[:1]
        matches = [
            row for row in tool_rows if str(row.get("mat_instr")).upper() == prefix
        ]
    values = [
        _coefficient(matches, "материал инструмента", tool),
        _coefficient(
            _boundary(table_named(tables, life), "T", request.tool_life_min, cap=True),
            "стойкость инструмента",
            life,
        ),
    ]
    for column, value in (
        ("tverdost_hb", request.hardness_hb),
        ("tverdost_hrc", request.hardness_hrc),
        ("prochnost_mpa", request.strength_mpa),
    ):
        if value is not None:
            values.append(
                _coefficient(
                    _boundary(table_named(tables, material), column, value, cap=True),
                    "свойство материала детали",
                    material,
                )
            )
    if request.machinability is not None:
        values.append(
            AdemTabularCorrectionDTO(
                name="обрабатываемость",
                value=request.machinability,
                source="Входные данные перехода",
            )
        )
    return values


def _passport_value(value: Decimal, series: Series, label: str) -> Decimal:
    if not series.values or min(series.values) <= 0:
        raise MachiningDataError(f"В паспорте отсутствует положительный ряд «{label}».")
    if series.stepped:
        return find_diskr(series.values, value)
    return min(max(value, series.values[0]), series.values[-1])


def _column_series(
    passport: MachinePassport,
    column: str,
    unit: str,
    limits: tuple[str, str] | None = None,
) -> Series | None:
    raw = str(passport.raw.get(column) or "")
    values = parse_series(raw)
    if values:
        return Series(tuple(values), unit, (column,), raw, ";" in raw)
    if limits is None:
        return None
    lower = number(passport.raw.get(limits[0]))
    upper = number(passport.raw.get(limits[1]))
    if lower is None or upper is None:
        return None
    return Series(
        tuple(sorted({lower, upper})), unit, limits, f"{lower}...{upper}", False
    )


def _feed_mm_min(value: Decimal, series: Series, rpm: Decimal) -> Decimal:
    unit = series.unit.casefold().replace(" ", "")
    if unit == "мм/мин":
        scale = Decimal(1)
    elif unit == "м/мин":
        scale = Decimal(1000)
    elif unit == "мм/об":
        scale = rpm
    else:
        raise MachiningDataError(
            f"Неизвестная единица паспортной подачи «{series.unit}»."
        )
    return _passport_value(value / scale, series, "подача") * scale


def _mode_values(
    rpm: Decimal,
    feed: Decimal,
    diameter: Decimal,
    teeth: int | None,
    *,
    pi: Decimal = PI,
) -> AdemModeValuesDTO:
    return AdemModeValuesDTO(
        rpm=rpm,
        speed=pi * diameter * rpm / 1000,
        speed_unit="m/min",
        feed=feed,
        feed_unit="mm/min",
        feed_mm_per_rev=feed / rpm,
        feed_mm_per_tooth=feed / (rpm * teeth) if teeth else None,
    )


def cutting_rpm_series(
    request: AdemDrillingRequestDTO | AdemMillingRequestDTO,
    passport: MachinePassport,
) -> Series:
    series = passport.rpm
    if isinstance(request, AdemDrillingRequestDTO):
        if passport.max_drill and request.diameter_mm > passport.max_drill.value:
            raise MachiningDataError(
                f"Диаметр превышает паспортный предел {passport.max_drill.value} мм."
            )
    elif request.spindle is not None:
        column, limits = {
            "horizontal": ("NSHP_GOR", ("DOWNSHPG", "UPSHPG")),
            "vertical": ("NSHP_VER", ("DOWNSHPV", "UPSHPV")),
        }[request.spindle]
        unit = str(passport.raw.get(f"ED{column}") or "об/мин")
        series = _column_series(passport, column, unit, limits)
    elif series is not None and len(series.columns) > 1:
        raise MachiningDataError("Выберите шпиндель фрезерного станка.")
    if series is None or series.unit.strip() != "об/мин":
        raise MachiningDataError(
            "У станка нет ряда оборотов для выбранного шпинделя в об/мин."
        )
    return series


def tabular_cutting_case(
    request: AdemDrillingRequestDTO | AdemMillingRequestDTO,
    tables: Mapping[str, Rows],
    passport: MachinePassport,
    version: str,
) -> AdemMachiningCaseDTO:
    assert request.work_travel_mm is not None and request.group_id is not None
    rpm_series = cutting_rpm_series(request, passport)
    names = cutting_table_names(request.kind)
    table = names[0]
    rows = [
        row
        for row in table_named(tables, table)
        if number(row.get("gruppa_obr_mater")) == request.group_id
    ]
    teeth = None
    axis = "longitudinal"
    if isinstance(request, AdemDrillingRequestDTO):
        operation = DRILL_OPERATIONS[request.operation]
        rows = [row for row in rows if number(row.get("gr_name_perehod")) == operation]
    else:
        axis = request.feed_axis
        teeth = request.teeth

    diameter_rows = _boundary(rows, "D", request.diameter_mm)
    if isinstance(request, AdemMillingRequestDTO):
        depth_rows = _boundary(
            [row for row in rows if _positive(row, "D") >= request.diameter_mm],
            "t",
            request.depth_mm,
        )
        width_rows = _boundary(diameter_rows, "B", request.width_mm)
        rows = [row for row in width_rows if row in depth_rows]
    else:
        rows = diameter_rows
    if not rows:
        raise MachiningDataError(
            f"В {table} нет строки для заданной группы и размеров перехода."
        )
    row = min(rows, key=lambda item: int(item["kod_id"]))

    if str(row.get("edn")).strip() != "об/мин":
        raise MachiningDataError(f"Неизвестная единица оборотов в {table}.")
    corrections = _corrections(request, tables, names)
    factor = math.prod(item.value for item in corrections)
    rpm = (_positive(row, "n") * factor).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    if rpm <= 0:
        raise MachiningDataError("Поправки дали нулевые обороты.")
    feed = _positive(row, "Sm")
    if isinstance(request, AdemDrillingRequestDTO):
        feed *= factor
    accepted_rpm = _passport_value(rpm, rpm_series, "обороты")
    feed_series = passport.feeds.get(axis)
    notes: list[str] = []
    sources = {
        "mode": f"ADEM · rerez_tabl.mdb · {table} · KOD_ID {row['kod_id']}",
        "rpm": _passport_source(passport, *rpm_series.columns),
        "to_min": TIME_SOURCE,
    }
    if feed_series is None:
        raw_feed = str(passport.raw.get("SPRODOL") or "").strip().casefold()
        if request.kind != "drilling" or not raw_feed.startswith("ручн"):
            raise MachiningDataError(
                "У станка отсутствует паспортный ряд подачи для выбранной оси."
            )
        accepted_feed = feed
        notes.append(
            "Ручная подача. Табличную величину для расчёта времени "
            "следует подтвердить на станке."
        )
        sources["feed"] = _passport_source(passport, "SPRODOL")
    else:
        accepted_feed = _feed_mm_min(feed, feed_series, accepted_rpm)
        sources["feed"] = _passport_source(passport, *feed_series.columns)
    to_min = request.work_travel_mm * request.passes / accepted_feed
    return AdemMachiningCaseDTO(
        package_version=version,
        kind=request.kind,
        method="tabular",
        machine_model=passport.model,
        recommended=_mode_values(rpm, feed, request.diameter_mm, teeth),
        accepted=_mode_values(accepted_rpm, accepted_feed, request.diameter_mm, teeth),
        depth_mm=(
            request.depth_mm if isinstance(request, AdemMillingRequestDTO) else None
        ),
        width_mm=(
            request.width_mm if isinstance(request, AdemMillingRequestDTO) else None
        ),
        passes=request.passes,
        to_min=to_min,
        work_travel_mm=request.work_travel_mm,
        formula="L · i / Sмин",
        corrections=corrections,
        sources=sources,
        notes=notes,
        project_time_min=request.project_time_min,
        delta_min=(
            None
            if request.project_time_min is None
            else to_min - request.project_time_min
        ),
    )


def _passport_source(passport: MachinePassport, *columns: str) -> str:
    return (
        f"ADEM · {PASSPORT_SOURCE} · {passport.table} · KOD_ID {passport.row_key}"
        f" · {', '.join(columns)}"
    )


def plunge_grinding_case(
    request: AdemGrindingRequestDTO,
    passport: MachinePassport,
    version: str,
    ref_tables: Mapping[str, RefTable] | None = None,
) -> AdemMachiningCaseDTO:
    if (
        passport.max_part_diameter is None
        or request.part_diameter_mm > passport.max_part_diameter.value
    ):
        raise MachiningDataError("Диаметр детали требует проверки по паспорту станка.")
    if (
        passport.max_part_length is None
        or request.ground_width_mm > passport.max_part_length.value
    ):
        raise MachiningDataError(
            "Ширина шлифования требует проверки по паспорту станка."
        )
    rpm = _column_series(passport, "NSHP_GOR", "об/мин")
    unit = str(passport.raw.get("EDSKR_POP_VREZ") or "")
    feed = _column_series(passport, "SKR_POP_VREZ", unit)
    if rpm is None or feed is None:
        raise MachiningDataError(
            "В паспорте нет ряда оборотов круга или поперечной врезной подачи."
        )
    if _passport_value(request.wheel_rpm, rpm, "обороты круга") != request.wheel_rpm:
        raise MachiningDataError("Обороты круга отсутствуют в паспортном ряду.")
    speed = PI * request.wheel_diameter_mm * request.wheel_rpm / 60_000
    if speed > request.wheel_limit_m_s:
        raise MachiningDataError(
            "Окружная скорость выше заданной предельной скорости круга."
        )
    sources = {
        "rpm": _passport_source(passport, "NSHP_GOR"),
        "feed": _passport_source(passport, "SKR_POP_VREZ", "EDSKR_POP_VREZ"),
        "wheel_limit": "Входные данные перехода",
        "to_min": PLUNGE_SOURCE,
    }
    allowance = request.radial_stock_mm
    recommended_rpm: Decimal | None = None
    accepted_rpm: Decimal | None = None
    if request.standard_conditions is not None:
        if ref_tables is None:
            raise MachiningDataError(
                "В опубликованной версии пакета нет таблиц врезного шлифования."
            )
        recommended_feed, recommended_rpm, allowance, corrections = _standard_plunge(
            request, ref_tables, speed, sources
        )
        workpiece_series = _column_series(passport, "NIZD", "об/мин")
        if workpiece_series is None:
            raise MachiningDataError("В паспорте отсутствуют обороты вращения детали.")
        accepted_rpm = _passport_value(
            recommended_rpm, workpiece_series, "обороты детали"
        )
        sources["workpiece_rpm"] = _passport_source(passport, "NIZD")
        accepted_feed = _feed_mm_min(recommended_feed, feed, request.wheel_rpm)
        method = "standard"
    else:
        assert allowance is not None and request.plunge_feed_mm_min is not None
        recommended_feed = request.plunge_feed_mm_min
        accepted_feed = _feed_mm_min(recommended_feed, feed, request.wheel_rpm)
        if accepted_feed != recommended_feed:
            raise MachiningDataError("Врезная подача отсутствует в паспортном ряду.")
        corrections = []
        method = "confirmed"
    recommended = AdemModeValuesDTO(
        rpm=request.wheel_rpm,
        speed=speed,
        speed_unit="m/s",
        feed=recommended_feed,
        feed_unit="mm/min",
        workpiece_rpm=recommended_rpm,
    )
    accepted = recommended.model_copy(
        update={"feed": accepted_feed, "workpiece_rpm": accepted_rpm}
    )
    to_min = allowance / accepted_feed
    return AdemMachiningCaseDTO(
        package_version=version,
        kind=request.kind,
        method=method,
        machine_model=passport.model,
        recommended=recommended,
        accepted=accepted,
        depth_mm=allowance,
        width_mm=request.ground_width_mm,
        passes=1,
        to_min=to_min,
        formula="t / Sпоп",
        sources=sources,
        corrections=corrections,
        project_time_min=request.project_time_min,
        delta_min=(
            None
            if request.project_time_min is None
            else to_min - request.project_time_min
        ),
    )


def _grinding_lines(ref_tables: Mapping[str, RefTable], name: str) -> tuple[str, ...]:
    path = f"{GRINDING_DIR}/{name}.txt"
    table = ref_tables.get(path)
    if table is None:
        raise MachiningDataError(f"В версии пакета отсутствует таблица {path}.")
    return table.lines


def _standard_plunge(
    request: AdemGrindingRequestDTO,
    ref_tables: Mapping[str, RefTable],
    wheel_speed: Decimal,
    sources: dict[str, str],
) -> tuple[Decimal, Decimal, Decimal, list[AdemTabularCorrectionDTO]]:
    conditions = request.standard_conditions
    assert conditions is not None

    def cell(
        name: str,
        row: Decimal,
        column: int | Decimal,
        start: int,
        end: int,
    ) -> tuple[str, str]:
        lines = _grinding_lines(ref_tables, name)
        source = f"ADEM · {GRINDING_DIR}/{name}.txt"
        selection = next(
            (
                index
                for index in range(start, min(end, len(lines)) + 1)
                if (limit := number(lines[index - 1].split("|")[0])) is not None
                and row <= limit
            ),
            None,
        )
        if selection is None:
            raise MachiningDataError(
                f"Значение {row} выходит за границы таблицы {name}."
            )
        try:
            value = choice_digit_from_table(
                lines,
                row_value=row,
                column_value=Decimal(column),
                first_row=selection,
                last_row=selection,
            )
        except TurningDataError as exc:
            raise MachiningDataError(f"{name}: {exc}") from exc
        return value, f"{source} · строка {selection}"

    diameter = request.part_diameter_mm
    allowance = request.radial_stock_mm
    if allowance is None:
        value, sources["depth"] = cell("Tabl_5_12_Pripusk", diameter, 1, 7, 13)
        allowance = _positive({"stock": value}, "stock")
    else:
        recommended_range, sources["depth_check"] = cell(
            "Tabl_5_12_Pripusk", diameter, 2, 7, 13
        )
        low, _, high = recommended_range.partition("-")
        if not (
            _positive({"min": low}, "min") / 2
            <= allowance
            <= _positive({"max": high}, "max") * 2
        ):
            raise MachiningDataError(
                f"Проверьте радиальный припуск по диапазону {recommended_range} мм."
            )
        sources["depth"] = "Входные данные перехода"

    group = conditions.grindability_group
    if group == 5:
        speed_class = 1
    elif group in (3, 4):
        speed_class = 3
    else:
        hardness = conditions.hardness_hrc
        assert hardness is not None
        speed_class = 1 if hardness < 31 else 2 if hardness <= 51 else 3
    speed_value, sources["workpiece_rpm_recommendation"] = cell(
        "Tabl_5_12_Nizd", diameter, speed_class, 7, 13
    )
    part_rpm = _positive({"rpm": speed_value}, "rpm")

    first = next(
        (
            start
            for limit, start in (
                (20, 8),
                (25, 14),
                (32, 20),
                (40, 26),
                (50, 32),
                (80, 38),
                (3000, 44),
            )
            if diameter <= limit
        ),
        None,
    )
    if first is None:
        raise MachiningDataError("Диаметр выше диапазона таблицы 5.12.")
    base, sources["feed_recommendation"] = cell(
        "Tabl_5_12_Spop_vrez", allowance, request.ground_width_mm, first, first + 3
    )
    feed = _positive({"feed": base}, "feed")

    group_row = 8 + (group - 1) * 7
    corrections = []
    for name, row, column, begin, end in (
        (
            "K1",
            Decimal(conditions.tolerance_grade),
            conditions.roughness_ra_um,
            group_row,
            group_row + 4,
        ),
        ("K2", wheel_speed, request.wheel_diameter_mm, 7, 8),
        ("K3", Decimal(1), conditions.inspection_method, 7, 7),
        ("K4", request.ground_width_mm / diameter, conditions.surface_type, 7, 8),
    ):
        value, source = cell(f"Tabl_5_13_{name}", row, column, begin, end)
        corrections.append(
            AdemTabularCorrectionDTO(
                name=name,
                value=_positive({name: value}, name),
                source=source,
            )
        )
    hardness_rows = _grinding_lines(ref_tables, "Tabl_5_11_K6")
    for index, line in enumerate(hardness_rows[6:26], start=7):
        grade, _, tail = line.partition("|")
        if grade.strip().casefold() == conditions.wheel_hardness.strip().casefold():
            corrections.append(
                AdemTabularCorrectionDTO(
                    name="K6",
                    value=_positive({"K6": tail.split("|")[0]}, "K6"),
                    source=f"ADEM · {GRINDING_DIR}/Tabl_5_11_K6.txt · строка {index}",
                )
            )
            break
    else:
        raise MachiningDataError(
            "В таблице ADEM 5.11 отсутствует указанная твёрдость круга."
        )
    return (
        feed * math.prod(item.value for item in corrections),
        part_rpm,
        allowance,
        corrections,
    )
