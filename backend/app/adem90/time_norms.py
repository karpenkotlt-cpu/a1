"""Нормы установки, измерения и наладки для универсального токарного станка."""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, Literal

from app.adem90.compare import number, table_named
from app.adem90.machining import TIME_SOURCE, MachiningDataError
from app.adem90.passports import MachinePassport
from app.domain.dto.adem90 import (
    AdemNormLineDTO,
    AdemTimeCaseDTO,
    AdemTimeCaseRequestDTO,
)

SOURCE = "GMD/BASE/auxiliary_time.mdb"
TABLES = (
    "UST_AUXILIARY_TIME_3X",
    "IZM_AUXILIARY_TIME_MIKROM",
    "IZM_AUXILIARY_TIME_MIKROM_R",
    "AUXILIARY_TIME_PER_TOK",
    "TPZ_TIME_TOK",
    "TPZ_TIME_TOK_ORG",
    "K_TV",
    "TIME_REST",
)
MASS_COLUMNS = (
    ("0.25", "025"),
    ("0.5", "05"),
    ("1", "1"),
    ("3", "3"),
    ("5", "5"),
    ("8", "8"),
    ("12", "12"),
    ("20", "20"),
    ("30", "30"),
    ("80", "80"),
    ("200", "200"),
    ("500", "500"),
    ("1000", "1000"),
    ("3000", "3000"),
    ("5000", "5000"),
    ("10000", "10000"),
    ("15000", "15000"),
)
BATCH_COLUMNS = (
    (7, 6),
    (13, 10),
    (20, 16),
    (32, 25),
    (51, 40),
    (82, 63),
    (130, 100),
    (210, 160),
    (225, 250),
    (515, 400),
)
ZERO = Decimal(0)
Row = Mapping[str, Any]
Rows = Sequence[Row]
LineKind = Literal["installation", "measurement", "action", "setup", "preparation"]


def _column(
    table: str, keys: tuple[str, ...], row: Row | None, column: str
) -> tuple[Decimal, str]:
    value = number(row.get(column)) if row is not None else None
    source = f"ADEM · {SOURCE} · {table} · {'; '.join(keys)} · {column}"
    if value is None or value <= 0:
        raise MachiningDataError(f"Нет положительной нормы для {source}.")
    return value, source


def _line(
    tables: Mapping[str, Rows],
    table: str,
    key: str,
    row_id: int,
    column: str,
    kind: LineKind,
    count: int,
    default_label: str,
) -> AdemNormLineDTO:
    row = next(
        (row for row in table_named(tables, table) if number(row.get(key)) == row_id),
        None,
    )
    minutes, source = _column(table, (f"{key} {row_id}",), row, column)
    return AdemNormLineDTO(
        kind=kind,
        label=str((row or {}).get("ALLOWANCE") or default_label),
        basis="batch" if kind in {"setup", "preparation"} else "cycle",
        unit_minutes=minutes,
        count=count,
        minutes=minutes * count,
        source=source,
    )


def _minutes(lines: Sequence[AdemNormLineDTO], *kinds: LineKind) -> Decimal:
    return sum((line.minutes for line in lines if line.kind in kinds), ZERO)


def turning_time_case(
    request: AdemTimeCaseRequestDTO,
    tables: Mapping[str, Rows],
    passport: MachinePassport,
    version: str,
) -> AdemTimeCaseDTO:
    group = str(passport.group or "").strip().casefold()
    if "токарно-винторез" not in group and group != "токарные любые":
        raise MachiningDataError(
            "В расчёте норм требуется паспорт универсального токарного станка."
        )
    if passport.max_part_diameter is None:
        raise MachiningDataError(
            "Паспорт не содержит максимальный диаметр над станиной."
        )
    diameter = passport.max_part_diameter.value
    setup_band = next(
        (limit for limit in (250, 400, 630, 1000, 2000) if diameter <= limit), None
    )
    if setup_band is None:
        raise MachiningDataError(
            "Диаметр над станиной превышает диапазон норм наладки."
        )

    lines: list[AdemNormLineDTO] = []
    installation = request.installation
    if installation is not None:
        mass_band = next(
            (
                suffix
                for limit, suffix in MASS_COLUMNS
                if installation.part_mass_kg <= Decimal(limit)
            ),
            None,
        )
        if mass_band is None:
            raise MachiningDataError("Масса детали превышает диапазон норм установки.")
        lines.append(
            _line(
                tables,
                "UST_AUXILIARY_TIME_3X",
                "KOD_ID",
                installation.row_id,
                f"AUXILIARY_TIME_{mass_band}",
                "installation",
                installation.count,
                "Установка и снятие",
            )
        )

    for measurement in request.measurements:
        table = (
            "IZM_AUXILIARY_TIME_MIKROM_R"
            if measurement.lever
            else "IZM_AUXILIARY_TIME_MIKROM"
        )
        bands = (
            (25, 50, 100, 200, 300)
            if measurement.lever
            else (50, 100, 200, 500, 1000, 2000, 3000)
        )
        band = next(
            (limit for limit in bands if measurement.measured_length_mm <= limit), None
        )
        if band is None:
            raise MachiningDataError(
                "Длина измеряемой поверхности превышает диапазон нормы."
            )
        lines.append(
            _line(
                tables,
                table,
                "KOD",
                measurement.row_id,
                f"AUXILIARY_TIME_{band}",
                "measurement",
                measurement.count,
                "Измерение микрометром",
            )
        )
    for choice in request.actions:
        lines.append(
            _line(
                tables,
                "AUXILIARY_TIME_PER_TOK",
                "KOD",
                choice.row_id,
                "TIME",
                "action",
                choice.count,
                "Вспомогательное действие",
            )
        )
    for choice in request.setup:
        lines.append(
            _line(
                tables,
                "TPZ_TIME_TOK",
                "KOD",
                choice.row_id,
                f"D_{setup_band}",
                "setup",
                choice.count,
                "Наладка",
            )
        )
    for choice in request.preparation:
        lines.append(
            _line(
                tables,
                "TPZ_TIME_TOK_ORG",
                "KOD",
                choice.row_id,
                f"D_{setup_band}",
                "preparation",
                choice.count,
                "Организационная подготовка",
            )
        )
    if len({line.source for line in lines}) != len(lines):
        raise MachiningDataError("Повтор нормы задавайте кратностью в одной строке.")

    to_cycle = request.operation_cutting_min
    if to_cycle is None:
        to_cycle = sum((segment.minutes() for segment in request.cutting_passes), ZERO)
    to = to_cycle / request.simultaneous_parts
    auxiliary = _minutes(lines, "installation", "measurement", "action")
    operational_base = to + auxiliary
    time_band = 4 if operational_base <= 6 else 8 if operational_base <= 18 else 30
    batch_band = next(
        (band for limit, band in BATCH_COLUMNS if request.batch_size <= limit), 630
    )
    ktv = next(
        (
            row
            for row in table_named(tables, "K_TV")
            if number(row.get("TOP")) == time_band
        ),
        None,
    )
    factor, factor_source = _column(
        "K_TV", (f"TOP {time_band}",), ktv, f"N_{batch_band}"
    )
    tv = auxiliary * factor / request.simultaneous_parts
    operational = to + tv
    rest_band = next(
        limit for limit in (250, 420, 630, 1000, 2000) if diameter <= limit
    )
    rest = next(
        (
            row
            for row in table_named(tables, "TIME_REST")
            if number(row.get("MACH")) == 1
            and number(row.get("PARAMETER")) == rest_band
        ),
        None,
    )
    rest_percent, rest_source = _column(
        "TIME_REST", ("MACH 1", f"PARAMETER {rest_band}"), rest, "TIME"
    )
    increment = operational * rest_percent / 100
    piece = (operational + increment) * request.piece_factor
    setup = _minutes(lines, "setup")
    preparation = _minutes(lines, "preparation")
    tpz = setup + preparation
    piece_calculation = piece + tpz / request.batch_size
    return AdemTimeCaseDTO(
        package_version=version,
        machine_model=passport.model,
        lines=lines,
        batch_size=request.batch_size,
        simultaneous_parts=request.simultaneous_parts,
        to_min_per_part=to,
        tv_factor=factor,
        tv_min_per_part=tv,
        operational_min_per_part=operational,
        service_and_rest_percent=rest_percent,
        service_and_rest_min_per_part=increment,
        piece_factor=request.piece_factor,
        piece_min_per_part=piece,
        setup_min_per_batch=setup,
        preparation_min_per_batch=preparation,
        tpz_min_per_batch=tpz,
        piece_calculation_min_per_part=piece_calculation,
        total_min_per_batch=piece * request.batch_size + tpz,
        project_time_min=request.project_time_min,
        delta_min_per_part=(
            None
            if request.project_time_min is None
            else piece_calculation - request.project_time_min
        ),
        sources={
            "to_min_per_part": (
                TIME_SOURCE if request.cutting_passes else "Входные данные операции"
            ),
            "tv_factor": factor_source,
            "service_and_rest_percent": rest_source,
            "piece_min_per_part": "ADEM · 00000148.alg",
            "piece_calculation_min_per_part": "ADEM · 00000150.alg",
        },
    )
