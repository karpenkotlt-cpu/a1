"""Режимы и основное время переходов по данным пакета ADEM90."""

import math
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Any

from app.adem90.compare import number, table_named
from app.adem90.passports import PASSPORT_SOURCE, MachinePassport, Series, parse_series
from app.adem90.ref_tables import GRINDING_DIR, RefTable
from app.adem90.turning import TurningDataError, choice_digit_from_table, find_diskr
from app.domain.dto.adem90 import (
    AdemCuttingRequestDTO,
    AdemDrillingRequestDTO,
    AdemGrindingConditionsDTO,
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
LONGITUDINAL_SOURCE = "ADEM · ALG_RR_SHLIF/Raschet_VidShlif_2.alg"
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
        operation=(
            request.operation if isinstance(request, AdemDrillingRequestDTO) else None
        ),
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


def _grinding_wheel_speed(
    request: AdemGrindingRequestDTO,
    passport: MachinePassport,
) -> Decimal:
    rpm = _column_series(passport, "NSHP_GOR", "об/мин")
    if rpm is None:
        raise MachiningDataError("В паспорте отсутствуют обороты круга.")
    if _passport_value(request.wheel_rpm, rpm, "обороты круга") != request.wheel_rpm:
        raise MachiningDataError("Обороты круга отсутствуют в паспортном ряду.")
    speed = PI * request.wheel_diameter_mm * request.wheel_rpm / 60_000
    if speed > request.wheel_limit_m_s:
        raise MachiningDataError(
            "Окружная скорость выше заданной предельной скорости круга."
        )
    return speed


def _check_grinding_geometry(
    diameter: Decimal,
    length: Decimal,
    passport: MachinePassport,
) -> None:
    if (
        passport.max_part_diameter is None
        or diameter > passport.max_part_diameter.value
    ):
        raise MachiningDataError("Диаметр детали требует проверки по паспорту станка.")
    if passport.max_part_length is None or length > passport.max_part_length.value:
        raise MachiningDataError("Размер поверхности превышает длину по паспорту.")


def plunge_grinding_case(
    request: AdemGrindingRequestDTO,
    passport: MachinePassport,
    version: str,
    ref_tables: Mapping[str, RefTable] | None = None,
) -> AdemMachiningCaseDTO:
    assert request.ground_width_mm is not None
    _check_grinding_geometry(
        request.part_diameter_mm, request.ground_width_mm, passport
    )
    unit = str(passport.raw.get("EDSKR_POP_VREZ") or "")
    feed = _column_series(passport, "SKR_POP_VREZ", unit)
    if feed is None:
        raise MachiningDataError(
            "В паспорте отсутствует ряд поперечной врезной подачи."
        )
    speed = _grinding_wheel_speed(request, passport)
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
        operation=request.operation,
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


def _grinding_cell(
    ref_tables: Mapping[str, RefTable],
    name: str,
    row: Decimal,
    column: int | Decimal,
    start: int,
    end: int,
) -> tuple[str, str]:
    lines = _grinding_lines(ref_tables, name)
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
        raise MachiningDataError(f"Значение {row} выходит за границы таблицы {name}.")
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
    return value, f"ADEM · {GRINDING_DIR}/{name}.txt · строка {selection}"


def _wheel_hardness(
    ref_tables: Mapping[str, RefTable], hardness: str
) -> AdemTabularCorrectionDTO:
    lines = _grinding_lines(ref_tables, "Tabl_5_11_K6")
    for index, line in enumerate(lines[6:26], start=7):
        grade, _, tail = line.partition("|")
        if grade.strip().casefold() == hardness.strip().casefold():
            return AdemTabularCorrectionDTO(
                name="K6",
                value=_positive({"K6": tail.split("|")[0]}, "K6"),
                source=f"ADEM · {GRINDING_DIR}/Tabl_5_11_K6.txt · строка {index}",
            )
    raise MachiningDataError(
        "В таблице ADEM 5.11 отсутствует указанная твёрдость круга."
    )


def _grinding_speed_class(conditions: AdemGrindingConditionsDTO) -> int:
    if conditions.grindability_group == 5:
        return 1
    if conditions.grindability_group in (3, 4):
        return 3
    hardness = conditions.hardness_hrc
    assert hardness is not None
    return 1 if hardness < 31 else 2 if hardness <= 51 else 3


def _standard_plunge(
    request: AdemGrindingRequestDTO,
    ref_tables: Mapping[str, RefTable],
    wheel_speed: Decimal,
    sources: dict[str, str],
) -> tuple[Decimal, Decimal, Decimal, list[AdemTabularCorrectionDTO]]:
    conditions = request.standard_conditions
    assert conditions is not None and request.ground_width_mm is not None
    cell = partial(_grinding_cell, ref_tables)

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
    speed_class = _grinding_speed_class(conditions)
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
    corrections.append(_wheel_hardness(ref_tables, conditions.wheel_hardness))
    return (
        feed * math.prod(item.value for item in corrections),
        part_rpm,
        allowance,
        corrections,
    )


def longitudinal_grinding_case(
    request: AdemGrindingRequestDTO,
    passport: MachinePassport,
    version: str,
    ref_tables: Mapping[str, RefTable] | None = None,
) -> AdemMachiningCaseDTO:
    length = request.ground_length_mm
    assert length is not None
    if "круглошлифов" not in str(passport.group or "").casefold():
        raise MachiningDataError("Требуется паспорт круглошлифовального станка.")
    _check_grinding_geometry(request.part_diameter_mm, length, passport)
    speed = _grinding_wheel_speed(request, passport)
    long_unit = str(passport.raw.get("EDPRODPODACHI") or "").strip().casefold()
    cross_unit = str(passport.raw.get("EDSKR_POP_PERIOD") or "").strip().casefold()
    if long_unit not in {"м/мин", "мм/мин"}:
        raise MachiningDataError(
            f"Неизвестная единица продольной подачи «{long_unit}»."
        )
    cross_scale = {"мм/ход": 1, "мм/дв.ход": 2}.get(cross_unit.replace(" ", ""))
    if cross_scale is None:
        raise MachiningDataError(
            f"Неизвестная единица поперечной подачи «{cross_unit}»."
        )
    longitudinal = _column_series(passport, "PRODPODACHI", long_unit)
    cross = _column_series(passport, "SKR_POP_PERIOD", cross_unit)
    if longitudinal is None or cross is None:
        raise MachiningDataError("В паспорте отсутствует ряд подач для шлифования.")

    sources = {
        "rpm": _passport_source(passport, "NSHP_GOR"),
        "feed": _passport_source(passport, "PRODPODACHI", "EDPRODPODACHI"),
        "cross_feed_mm_per_stroke": _passport_source(
            passport, "SKR_POP_PERIOD", "EDSKR_POP_PERIOD"
        ),
        "wheel_limit": "Входные данные перехода",
        "to_min": LONGITUDINAL_SOURCE,
    }
    part_rpm = None
    accepted_rpm = None
    allowance: Decimal | None
    long_feed: Decimal | None
    cross_feed: Decimal | None
    if request.standard_conditions is not None:
        if ref_tables is None:
            raise MachiningDataError("В пакете нет таблиц продольного шлифования.")
        long_feed, cross_feed, part_rpm, allowance, corrections = (
            _standard_longitudinal(request, ref_tables, speed, longitudinal, sources)
        )
        workpiece = _column_series(passport, "NIZD", "об/мин")
        if workpiece is None:
            raise MachiningDataError("В паспорте отсутствуют обороты вращения детали.")
        accepted_rpm = _passport_value(part_rpm, workpiece, "обороты детали")
        sources["workpiece_rpm"] = _passport_source(passport, "NIZD")
        method = "standard"
    else:
        allowance = request.radial_stock_mm
        long_feed = request.longitudinal_feed_mm_min
        cross_feed = request.cross_feed_mm_per_stroke
        assert (
            allowance is not None and long_feed is not None and cross_feed is not None
        )
        corrections = []
        sources["depth"] = "Входные данные перехода"
        method = "confirmed"

    accepted_long = _feed_mm_min(long_feed, longitudinal, request.wheel_rpm)
    accepted_cross = (
        _passport_value(
            cross_feed * cross_scale, cross, "поперечная периодическая подача"
        )
        / cross_scale
    )
    if method == "confirmed" and (
        accepted_long != long_feed or accepted_cross != cross_feed
    ):
        raise MachiningDataError("Подтверждённая подача отсутствует в паспортном ряду.")
    recommended = AdemModeValuesDTO(
        rpm=request.wheel_rpm,
        speed=speed,
        speed_unit="m/s",
        feed=long_feed,
        feed_unit="mm/min",
        cross_feed_mm_per_stroke=cross_feed,
        workpiece_rpm=part_rpm,
    )
    accepted = recommended.model_copy(
        update={
            "feed": accepted_long,
            "cross_feed_mm_per_stroke": accepted_cross,
            "workpiece_rpm": accepted_rpm,
        }
    )
    to_min = length * allowance / (accepted_long * accepted_cross)
    return AdemMachiningCaseDTO(
        package_version=version,
        kind=request.kind,
        operation=request.operation,
        method=method,
        machine_model=passport.model,
        recommended=recommended,
        accepted=accepted,
        depth_mm=allowance,
        passes=1,
        work_travel_mm=length,
        to_min=to_min,
        formula="L × t / (Sпрод × Sпоп)",
        sources=sources,
        corrections=corrections,
        notes=(
            ["Столбец поперечной подачи выбран по диаметру изделия по алгоритму ADEM."]
            if method == "standard"
            else []
        ),
        project_time_min=request.project_time_min,
        delta_min=(
            None
            if request.project_time_min is None
            else to_min - request.project_time_min
        ),
    )


def _standard_longitudinal(
    request: AdemGrindingRequestDTO,
    ref_tables: Mapping[str, RefTable],
    wheel_speed: Decimal,
    longitudinal: Series,
    sources: dict[str, str],
) -> tuple[Decimal, Decimal, Decimal, Decimal, list[AdemTabularCorrectionDTO]]:
    conditions = request.standard_conditions
    length = request.ground_length_mm
    wheel_width = request.wheel_width_mm
    assert conditions is not None and length is not None and wheel_width is not None
    cell = partial(_grinding_cell, ref_tables)
    diameter = request.part_diameter_mm
    speed_class = _grinding_speed_class(conditions)
    value, sources["workpiece_rpm_recommendation"] = cell(
        "Tabl_5_15_Nizd", diameter, speed_class, 7, 11
    )
    part_rpm = _positive({"nизд": value}, "nизд")
    feed_class = 2 if conditions.grindability_group in (3, 4) else speed_class
    width_section = 20 if wheel_width <= 40 else 40 if wheel_width <= 50 else 60
    first = width_section + 6 * (feed_class - 1)
    value, sources["feed_recommendation"] = cell(
        "Tabl_5_15_Sprodizd", diameter, conditions.roughness_ra_um, first, first + 4
    )
    hardness = _wheel_hardness(ref_tables, conditions.wheel_hardness)
    long_feed = _positive({"Sпрод": value}, "Sпрод") * hardness.value
    accepted_long = _feed_mm_min(long_feed, longitudinal, request.wheel_rpm)

    allowance = request.radial_stock_mm
    if allowance is None:
        value, sources["depth"] = cell("Tabl_5_16_Pripusk", accepted_long, 1, 7, 9)
        allowance = _positive({"припуск": value}, "припуск")
    else:
        limits, sources["depth_check"] = cell(
            "Tabl_5_16_Pripusk", accepted_long, 2, 7, 9
        )
        lower, _, upper = limits.partition("-")
        if not (
            _positive({"минимум": lower}, "минимум") / 2
            <= allowance
            <= _positive({"максимум": upper}, "максимум") * 2
        ):
            raise MachiningDataError(
                f"Проверьте радиальный припуск по диапазону {limits} мм."
            )
        sources["depth"] = "Входные данные перехода"

    feed_limits = (
        300,
        500,
        700,
        1000,
        1400,
        1700,
        2100,
        2500,
        3000,
        3600,
        4300,
        5000,
        7500,
        20000,
    )
    band = next(
        (index for index, limit in enumerate(feed_limits) if accepted_long <= limit),
        None,
    )
    if band is None:
        raise MachiningDataError("Продольная подача выше диапазона таблицы 5.16.")
    first = 8 + band * 6
    # Raschet_VidShlif_2.alg передаёт в столбец диаметр изделия (_rr_dd).
    value, sources["cross_feed_recommendation"] = cell(
        "Tabl_5_16_Spop_period", allowance, diameter, first, first + 3
    )
    cross_feed = _positive({"Sпоп": value}, "Sпоп") * hardness.value
    corrections = []
    for name, table, row, column, end in (
        (
            "K1",
            "Tabl_5_17_K1",
            Decimal(conditions.grindability_group),
            conditions.tolerance_grade,
            11,
        ),
        ("K2", "Tabl_5_13_K2", wheel_speed, request.wheel_diameter_mm, 8),
        ("K3", "Tabl_5_17_K3", Decimal(1), conditions.inspection_method, 7),
        ("K4", "Tabl_5_17_K4", length / diameter, conditions.surface_type, 8),
    ):
        value, source = cell(table, row, column, 7, end)
        corrections.append(
            AdemTabularCorrectionDTO(
                name=name,
                value=_positive({name: value}, name),
                source=source,
            )
        )
    k1, k2, k3, k4 = (item.value for item in corrections)
    cross_feed *= k1 * k2 * k3
    if conditions.surface_type <= 2:
        cross_feed *= k4
    else:
        long_feed = accepted_long * k4
    return long_feed, cross_feed, part_rpm, allowance, [*corrections, hardness]
