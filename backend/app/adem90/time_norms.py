"""Пооперационные нормы установки, вспомогательных действий и наладки ADEM."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.adem90.compare import number, table_named
from app.adem90.machining import TIME_SOURCE, MachiningDataError
from app.adem90.passports import MachinePassport
from app.domain.dto.adem90 import (
    AdemNormChoiceDTO,
    AdemNormKind,
    AdemNormLineDTO,
    AdemNormOptionDTO,
    AdemTimeCaseDTO,
    AdemTimeCaseRequestDTO,
    AdemTimeKind,
    AdemTimeMachineRequestDTO,
    AdemTimeOptionsDTO,
    AdemTimeOptionsRequestDTO,
)

SOURCE = "GMD/BASE/auxiliary_time.mdb"
TABLES = (
    "UST_AUXILIARY_TIME_3X",
    "UST_AUXILIARY_TIME_TISKI",
    "UST_AUXILIARY_TIME_ZENTER",
    "IZM_AUXILIARY_TIME_MIKROM",
    "IZM_AUXILIARY_TIME_MIKROM_R",
    "AUXILIARY_TIME_PER_TOK",
    "AUXILIARY_TIME_PER_MILL",
    "AUXILIARY_TIME_PER_DRILL",
    "AUXILIARY_TIME_PER_KRSCHLIF",
    "TPZ_TIME_TOK",
    "TPZ_TIME_TOK_ORG",
    "TPZ_TIME_MILL",
    "TPZ_TIME_MILL_ORG",
    "TPZ_TIME_DRILL",
    "TPZ_TIME_DRILL_ORG",
    "TPZ_TIME_KRUGSCHLIF",
    "TPZ_TIME_KRUGSCHLIF_ORG",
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
VISE = "UST_AUXILIARY_TIME_TISKI"
CENTERS = "UST_AUXILIARY_TIME_ZENTER"
VISE_MASS_COLUMNS = (
    ("0.05", "005"),
    ("0.08", "008"),
    *MASS_COLUMNS[:9],
)


@dataclass(frozen=True)
class TimeProfile:
    dimension_label: str
    installation_table: str
    action_table: str
    setup_table: str
    setup_prefix: str
    setup_bands: tuple[int, ...]
    rest_machine: int
    rest_bands: tuple[int, ...]


PROFILES: dict[AdemTimeKind, TimeProfile] = {
    "turning": TimeProfile(
        "максимальный диаметр над станиной",
        "UST_AUXILIARY_TIME_3X",
        "AUXILIARY_TIME_PER_TOK",
        "TPZ_TIME_TOK",
        "D_",
        (250, 400, 630, 1000, 2000),
        1,
        (250, 420, 630, 1000, 2000),
    ),
    "milling": TimeProfile(
        "длину стола",
        VISE,
        "AUXILIARY_TIME_PER_MILL",
        "TPZ_TIME_MILL",
        "L_",
        (630, 1250, 2500, 4000, 6300, 8000, 15000),
        8,
        (750, 1200, 2000, 3000, 5000, 10000, 20000),
    ),
    "drilling": TimeProfile(
        "максимальный диаметр сверления",
        VISE,
        "AUXILIARY_TIME_PER_DRILL",
        "TPZ_TIME_DRILL",
        "D_",
        (25, 40, 50, 80),
        7,
        (12, 25, 50, 100),
    ),
    "grinding": TimeProfile(
        "максимальный диаметр устанавливаемого изделия",
        CENTERS,
        "AUXILIARY_TIME_PER_KRSCHLIF",
        "TPZ_TIME_KRUGSCHLIF",
        # Tpz_time_krugschlif.alg выбирает D_200 при паспортном D <= 250.
        "D_",
        (250, 360, 560),
        9,
        (200, 360, 560),
    ),
}


@dataclass(frozen=True)
class NormSelection:
    table: str
    column: str
    label: str
    key: str = "KOD"


def _band(value: Decimal, bands: tuple[int, ...]) -> int | None:
    return next((limit for limit in bands if value <= limit), None)


def _machine_size(
    request: AdemTimeMachineRequestDTO,
    passport: MachinePassport,
    profile: TimeProfile,
) -> tuple[Decimal, str]:
    group = str(passport.group or "").strip().casefold()
    if request.kind == "turning" and (
        "токарно-винторез" not in group and group != "токарные любые"
    ):
        raise MachiningDataError(
            "В расчёте норм требуется паспорт универсального токарного станка."
        )
    if request.kind == "grinding" and "круглошлифов" not in group:
        raise MachiningDataError(
            "В расчёте норм требуется паспорт круглошлифовального станка."
        )
    dimension = {
        "turning": passport.max_part_diameter,
        "milling": passport.table_length,
        "drilling": passport.max_drill,
        "grinding": passport.max_part_diameter,
    }[request.kind]
    if dimension is not None and dimension.value > 0:
        return (
            dimension.value,
            f"ADEM · {passport.table} · {passport.model} · {dimension.column}",
        )
    if request.confirmed_machine_size_mm is None:
        raise MachiningDataError(
            f"Паспорт ADEM не содержит {profile.dimension_label}. "
            "Укажите подтверждённое значение."
        )
    return (
        request.confirmed_machine_size_mm,
        "Подтверждённое значение из параметров расчёта",
    )


def _process_norms(
    profile: TimeProfile,
    size: Decimal,
) -> dict[AdemNormKind, NormSelection | None]:
    setup_band = _band(size, profile.setup_bands)
    if profile.installation_table == CENTERS and setup_band == 250:
        setup_band = 200
    setup_column = f"{profile.setup_prefix}{setup_band}"
    action_band = (
        _band(size, (200, 300, 500)) if profile.installation_table == CENTERS else None
    )
    return {
        "action": (
            NormSelection(
                profile.action_table,
                f"TIME{action_band}" if action_band is not None else "TIME",
                "Вспомогательное действие",
            )
            if profile.installation_table != CENTERS or action_band is not None
            else None
        ),
        "setup": (
            NormSelection(profile.setup_table, setup_column, "Наладка")
            if setup_band is not None
            else None
        ),
        "preparation": (
            NormSelection(
                f"{profile.setup_table}_ORG", setup_column, "Организационная подготовка"
            )
            if setup_band is not None
            else None
        ),
    }


def _installation_norm(profile: TimeProfile, mass: Decimal) -> NormSelection:
    table = profile.installation_table
    mass_columns = {
        VISE: VISE_MASS_COLUMNS,
        CENTERS: MASS_COLUMNS[:13],
    }.get(table, MASS_COLUMNS)
    band = next(
        (suffix for limit, suffix in mass_columns if mass <= Decimal(limit)), None
    )
    if band is None:
        raise MachiningDataError("Масса детали превышает диапазон норм установки.")
    return NormSelection(
        table,
        f"AUXILIARY_TIME_{band}",
        "Установка и снятие",
        "КОД" if table in {VISE, CENTERS} else "KOD_ID",
    )


def _measurement_norm(length: Decimal, lever: bool) -> NormSelection:
    bands = (25, 50, 100, 200, 300) if lever else (50, 100, 200, 500, 1000, 2000, 3000)
    band = _band(length, bands)
    if band is None:
        raise MachiningDataError(
            "Длина измеряемой поверхности превышает диапазон нормы."
        )
    return NormSelection(
        "IZM_AUXILIARY_TIME_MIKROM_R" if lever else "IZM_AUXILIARY_TIME_MIKROM",
        f"AUXILIARY_TIME_{band}",
        "Измерение микрометром",
    )


def _column(
    table: str, keys: tuple[str, ...], row: Row | None, column: str
) -> tuple[Decimal, str]:
    value = number(row.get(column)) if row is not None else None
    source = f"ADEM · {SOURCE} · {table} · {'; '.join(keys)} · {column}"
    if value is None or value <= 0:
        raise MachiningDataError(f"Нет положительной нормы для {source}.")
    return value, source


def _norm_rows(
    tables: Mapping[str, Rows],
    norm: NormSelection,
    simultaneous_parts: int,
) -> Rows:
    rows = table_named(tables, norm.table)
    if norm.table == CENTERS and simultaneous_parts > 1:
        raise MachiningDataError(
            "Норма установки в центрах рассчитана на одну деталь за цикл."
        )
    if norm.table != VISE:
        return rows
    by_fixture: dict[tuple[Any, ...], Row] = {}
    for row in sorted(rows, key=lambda row: number(row.get("KOL")) or 1):
        if (number(row.get("KOL")) or 1) >= simultaneous_parts:
            fixture = tuple(
                row.get(field) for field in ("USTANOVKA", "SURFACE", "ADJUSTMENT")
            )
            by_fixture.setdefault(fixture, row)
    return list(by_fixture.values())


def _label(norm: NormSelection, row: Row) -> str:
    if row.get("ALLOWANCE"):
        return str(row["ALLOWANCE"])
    if norm.table == VISE:
        method = (
            "Винтовые тиски",
            "Пневматические тиски",
            "Эксцентриковые тиски",
            "Самоцентрирующие призматические тиски",
        )[int(row["USTANOVKA"])]
        if row.get("SURFACE") is None:
            return method
        surface = ("Обработанная или из проката", "Необработанная отливка")[
            int(row["SURFACE"])
        ]
        adjustment = ("без выверки", "выверка рейсмусом")[int(row["ADJUSTMENT"])]
        return f"{method} · {surface} · {adjustment} · до {row['KOL']} дет."
    if norm.table == CENTERS:
        method = (
            "В центрах с хомутиком",
            "В центрах без надевания хомутика",
            "В центрах с самозажимным поводковым патроном",
            "В центрах с самозажимным хомутиком",
            "В центрах и люнете с хомутиком",
            "В центрах и люнете без надевания хомутика",
        )[int(row["USTANOVKA"])]
        handling = ("вручную", "подъёмником станка", "мостовым краном")[
            int(row["FORM_UST"])
        ]
        advance = ("маховичком", "пневматикой или рукояткой", "звёздочкой")[
            int(row["INSTALL_ZENTER"])
        ]
        return f"{method} · {handling} · подвод бабки {advance}"
    if norm.table.startswith("IZM_"):
        if norm.table.endswith("_R"):
            return f"Рычажный микрометр до {row['SIZE_MK']} мм"
        division = number(row.get("CENA_DEL"))
        parameters = f" · деление {division.normalize():f} мм" if division else ""
        variant = f" · вид {row['VID']}" if row.get("VID") is not None else ""
        tip = f" · тип {row['TIP']}" if row.get("TIP") is not None else ""
        return f"Микрометр до {row['SIZE_MK']} мм{parameters}{variant}{tip}"
    return norm.label


def _line(
    tables: Mapping[str, Rows],
    norm: NormSelection,
    row_id: int,
    kind: AdemNormKind,
    count: int,
    simultaneous_parts: int = 1,
) -> AdemNormLineDTO:
    row = next(
        (
            row
            for row in _norm_rows(tables, norm, simultaneous_parts)
            if number(row.get(norm.key)) == row_id
        ),
        None,
    )
    minutes, source = _column(norm.table, (f"{norm.key} {row_id}",), row, norm.column)
    return AdemNormLineDTO(
        kind=kind,
        label=_label(norm, row or {}),
        basis="batch" if kind in {"setup", "preparation"} else "cycle",
        unit_minutes=minutes,
        count=count,
        minutes=minutes * count,
        source=source,
    )


def _minutes(lines: Sequence[AdemNormLineDTO], *kinds: AdemNormKind) -> Decimal:
    return sum((line.minutes for line in lines if line.kind in kinds), ZERO)


def piece_calculation_time(
    piece_min_per_part: Decimal, tpz_min_per_batch: Decimal, batch_size: int
) -> Decimal:
    """Штучно-калькуляционное время по 00000150.alg."""
    return piece_min_per_part + tpz_min_per_batch / batch_size


def _check_rest_band(profile: TimeProfile, size: Decimal) -> int:
    rest_band = _band(size, profile.rest_bands)
    if rest_band is None:
        raise MachiningDataError(
            "Размер станка превышает диапазон норм обслуживания и отдыха."
        )
    return rest_band


def operation_time_options(
    request: AdemTimeOptionsRequestDTO,
    tables: Mapping[str, Rows],
    passport: MachinePassport,
    version: str,
) -> AdemTimeOptionsDTO:
    profile = PROFILES[request.kind]
    size, source = _machine_size(request, passport, profile)
    _check_rest_band(profile, size)
    norms = _process_norms(profile, size)
    if request.part_mass_kg is not None:
        norms["installation"] = _installation_norm(profile, request.part_mass_kg)
    if request.measured_length_mm is not None:
        norms["measurement"] = _measurement_norm(
            request.measured_length_mm, request.lever
        )
    options: dict[AdemNormKind, list[AdemNormOptionDTO]] = {}
    for kind, norm in norms.items():
        options[kind] = []
        if norm is None:
            continue
        for row in _norm_rows(tables, norm, request.simultaneous_parts):
            minutes = number(row.get(norm.column))
            code = number(row.get(norm.key))
            if minutes is not None and minutes > 0 and code is not None and code > 0:
                options[kind].append(
                    AdemNormOptionDTO(
                        row_id=int(code),
                        label=_label(norm, row),
                        unit_minutes=minutes,
                    )
                )
    return AdemTimeOptionsDTO(
        package_version=version,
        machine_model=passport.model,
        machine_size_mm=size,
        machine_size_source=source,
        norms=options,
    )


def operation_time_case(
    request: AdemTimeCaseRequestDTO,
    tables: Mapping[str, Rows],
    passport: MachinePassport,
    version: str,
) -> AdemTimeCaseDTO:
    profile = PROFILES[request.kind]
    size, size_source = _machine_size(request, passport, profile)
    rest_band = _check_rest_band(profile, size)
    process_norms = _process_norms(profile, size)
    lines: list[AdemNormLineDTO] = []
    installation = request.installation
    if installation is not None:
        lines.append(
            _line(
                tables,
                _installation_norm(profile, installation.part_mass_kg),
                installation.row_id,
                "installation",
                installation.count,
                request.simultaneous_parts,
            )
        )
    for measurement in request.measurements:
        lines.append(
            _line(
                tables,
                _measurement_norm(measurement.measured_length_mm, measurement.lever),
                measurement.row_id,
                "measurement",
                measurement.count,
            )
        )
    selected_process: dict[AdemNormKind, Sequence[AdemNormChoiceDTO]] = {
        "action": request.actions,
        "setup": request.setup,
        "preparation": request.preparation,
    }
    for kind, choices in selected_process.items():
        if not choices:
            continue
        selected_norm = process_norms[kind]
        if selected_norm is None:
            raise MachiningDataError(
                "Размер станка превышает диапазон выбранной нормы."
            )
        lines.extend(
            _line(tables, selected_norm, choice.row_id, kind, choice.count)
            for choice in choices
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
    rest = next(
        (
            row
            for row in table_named(tables, "TIME_REST")
            if number(row.get("MACH")) == profile.rest_machine
            and number(row.get("PARAMETER")) == rest_band
        ),
        None,
    )
    rest_percent, rest_source = _column(
        "TIME_REST",
        (f"MACH {profile.rest_machine}", f"PARAMETER {rest_band}"),
        rest,
        "TIME",
    )
    increment = operational * rest_percent / 100
    piece = (operational + increment) * request.piece_factor
    setup = _minutes(lines, "setup")
    preparation = _minutes(lines, "preparation")
    tpz = setup + preparation
    piece_calculation = piece_calculation_time(piece, tpz, request.batch_size)
    return AdemTimeCaseDTO(
        package_version=version,
        machine_model=passport.model,
        kind=request.kind,
        machine_size_mm=size,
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
            "machine_size_mm": size_source,
            "to_min_per_part": (
                TIME_SOURCE if request.cutting_passes else "Входные данные операции"
            ),
            "tv_factor": factor_source,
            "service_and_rest_percent": rest_source,
            "piece_min_per_part": "ADEM · 00000148.alg",
            "piece_calculation_min_per_part": "ADEM · 00000150.alg",
        },
    )
