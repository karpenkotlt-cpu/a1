"""Паспорта станков ADEM по четырём группам: токарные, фрезерные, сверлильные,
шлифовальные.

Строка таблицы ``OBORP*`` хранит всё текстом: числа с запятой, ряды оборотов
через «;», диапазоны «a...b», пометки «бесступенчатая». Здесь строка
превращается в паспорт с числами, единицами и именами колонок-источников.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.adem90.compare import number, trim

Row = Mapping[str, Any]

PASSPORT_SOURCE = "GMD/BASE/ademgmd_rerez.mdb"
PASSPORT_TABLES: dict[str, str] = {
    "turning": "OBORPTOK",
    "milling": "OBORPFREZ",
    "drilling": "OBORPDRIL",
    "grinding": "OBORPSHLIF",
}
KIND_TITLES: dict[str, str] = {
    "turning": "Токарный",
    "milling": "Фрезерный",
    "drilling": "Сверлильный",
    "grinding": "Шлифовальный",
}
# Категория станка проекта → группа паспортов ADEM.
MACHINE_KINDS: dict[str, str] = {
    "TURNING_CNC": "turning",
    "TURNING_CONVENTIONAL": "turning",
    "MILLING_3AXIS": "milling",
    "MILLING_5AXIS": "milling",
    "DRILLING": "drilling",
    "GRINDING": "grinding",
}
# Поле карточки станка проекта → путь к полю паспорта ADEM.
PROJECT_FIELDS: dict[str, str] = {
    "max_turning_diameter_mm": "max_part_diameter_mm",
    "max_rpm": "rpm.max",
    "spindle_power_kw": "power_kw",
    "workspace_x_mm": "workspace_mm.x",
    "workspace_y_mm": "workspace_mm.y",
    "workspace_z_mm": "workspace_mm.z",
}
# Ключ переменной в форме паспорта → путь к полю паспорта. Форма даёт подписи
# и единицы, таблица OBORP* — значения; связь зафиксирована по алгоритмам ADEM.
FORM_LINKS: dict[str, dict[str, str]] = {
    "turning": {
        "_Dmaxnadstanino": "max_part_diameter_mm",
        "_Dmaxnadsuporto": "max_part_diameter_support_mm",
        "_Lmaxdlina": "max_part_length_mm",
        "_Hmaxvusotarezca": "tool_height_mm",
        "_Ndmoshnost": "power_kw",
        "_KPDdvigatelj": "efficiency",
        "_Px": "cutting_force",
        "_nshpindel": "rpm",
        "_prodpodachi": "feeds.longitudinal",
        "_poperpodachi": "feeds.cross",
    },
    "milling": {
        "_Dmaxnadstanino": "table_width_mm",
        "_Dmaxnadsuporto": "table_length_mm",
        "_displacementX": "workspace_mm.x",
        "_displacementY": "workspace_mm.y",
        "_displacementZ": "workspace_mm.z",
        "_Ndmoshnost": "power_kw",
        "_KPDdvigatelj": "efficiency",
        "_Px": "cutting_force",
        "_nshpindel_gor": "rpm",
        "_prodpodachi": "feeds.longitudinal",
        "_poperpodachi": "feeds.cross",
        "_vertpodachi": "feeds.vertical",
    },
    "drilling": {
        "_maxD_drill": "max_drill_mm",
        "_Dmaxnadstanino": "table_width_mm",
        "_Dmaxnadsuporto": "table_length_mm",
        "_Ndmoshnost": "power_kw",
        "_KPDdvigatelj": "efficiency",
        "_nshp_gor": "rpm",
        "_prodpodachi": "feeds.longitudinal",
    },
    "grinding": {
        "_DizdMax": "max_part_diameter_mm",
        "_LizdMax": "max_part_length_mm",
        "_Ndmoshnost": "power_kw",
        "_nizd": "rpm",
        "_nshp_gor": "rpm",
        "_nshp_ver": "rpm",
        "_prodpodachi": "feeds.longitudinal",
    },
}
_SPAN = re.compile(r"(\d+(?:[.,]\d+)?)(?:\.{2,3}|-|…)(\d+(?:[.,]\d+)?)(?:[xх*].*)?")


@dataclass(frozen=True)
class Value:
    value: Decimal
    unit: str
    column: str


@dataclass(frozen=True)
class Series:
    """Ряд значений: дискретные ступени или границы бесступенчатого диапазона."""

    values: tuple[Decimal, ...]
    unit: str
    columns: tuple[str, ...]
    text: str
    stepped: bool

    @property
    def minimum(self) -> Decimal | None:
        return self.values[0] if self.values else None

    @property
    def maximum(self) -> Decimal | None:
        return self.values[-1] if self.values else None


@dataclass(frozen=True)
class MachinePassport:
    kind: str
    table: str
    row_key: int
    model: str
    group: str | None
    power_kw: Value | None
    efficiency: Value | None
    cutting_force: Value | None
    rpm: Series | None
    feeds: dict[str, Series | None]
    # Токарные — Ø над станиной, шлифовальные — Ø изделия.
    max_part_diameter: Value | None
    # Токарные — Ø над суппортом.
    max_part_diameter_support: Value | None
    # Токарные — длина обработки, шлифовальные — длина изделия.
    max_part_length: Value | None
    # Фрезерные и сверлильные — ширина и длина стола.
    table_width: Value | None
    table_length: Value | None
    tool_height: Value | None
    max_drill: Value | None
    workspace: tuple[Value | None, Value | None, Value | None]
    raw: dict[str, Any]

    @property
    def source_label(self) -> str:
        return f"ADEM · {self.table} · {self.model}"


def parse_series(text: Any) -> list[Decimal]:
    values: list[Decimal] = []
    for part in str(text or "").replace(" ", "").split(";"):
        if not part:
            continue
        span = _SPAN.fullmatch(part)
        if span:
            values += [
                value
                for value in (number(span[1]), number(span[2]))
                if value is not None
            ]
            continue
        value = number(part)
        if value is not None:
            values.append(value)
    return sorted(set(values))


def _text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _value(row: Row, column: str, unit: str) -> Value | None:
    value = number(row.get(column))
    return None if value is None else Value(value, unit, column)


def _series(
    row: Row, columns: Sequence[str], unit_columns: Sequence[str], unit: str
) -> Series | None:
    """Ряд из колонки-списка вида «12,5;16;20»."""
    texts = [str(row.get(column) or "").strip() for column in columns]
    values: list[Decimal] = []
    for text in texts:
        values += parse_series(text)
    if not values:
        return None
    found_unit = next(
        (str(row.get(column)).strip() for column in unit_columns if row.get(column)),
        unit,
    )
    return Series(
        values=tuple(sorted(set(values))),
        unit=found_unit or unit,
        columns=tuple(
            column for column, text in zip(columns, texts, strict=True) if text
        ),
        text="; ".join(text for text in texts if text),
        stepped=any(";" in text for text in texts),
    )


def _speed(row: Row, columns: Sequence[str], units: Sequence[str]) -> Series | None:
    series = _series(row, columns, units, "об/мин")
    if series is not None and series.values:
        return series
    for low, high in (
        ("DOWNSHP", "UPSHP"),
        ("DOWNSHPG", "UPSHPG"),
        ("DOWNSHPV", "UPSHPV"),
    ):
        lower, upper = number(row.get(low)), number(row.get(high))
        if lower is not None and upper is not None:
            text = f"{row.get(low)}...{row.get(high)}"
            return Series(
                values=tuple(sorted({lower, upper})),
                unit="об/мин",
                columns=(low, high),
                text=text,
                stepped=False,
            )
    return None


def _feed(
    row: Row, column: str, unit_column: str, low: str, high: str, unit: str
) -> Series | None:
    series = _series(row, (column,), (unit_column,), unit)
    if series is not None and series.values:
        return series
    lower, upper = number(row.get(low)), number(row.get(high))
    if lower is None or upper is None:
        return None
    return Series(
        values=tuple(sorted({lower, upper})),
        unit=str(row.get(unit_column) or "").strip() or unit,
        columns=(low, high),
        text=f"{row.get(low)}...{row.get(high)}",
        stepped=False,
    )


def build_passport(kind: str, row: Row) -> MachinePassport:
    table = PASSPORT_TABLES[kind]
    common: dict[str, Any] = dict(
        kind=kind,
        table=table,
        row_key=int(row.get("KOD_ID") or 0),
        model=_text(row.get("MODEL_TIP")) or "",
        group=_text(row.get("GRUPPA")),
        power_kw=_value(row, "ND_MOSHNOS", "кВт"),
        efficiency=_value(row, "KPD_DVIG", "доля"),
        cutting_force=_value(row, "PX", "Н"),
        raw=dict(row),
    )
    if kind == "turning":
        length = _value(row, "L_MAX_IZD", "мм")
        return MachinePassport(
            rpm=_speed(row, ("NSHPINDEL",), ("EDNSHPIND",)),
            feeds={
                "longitudinal": _feed(
                    row, "SPRODOL", "EDSPRODOL", "DOWNPROD", "UPPROD", "мм/об"
                ),
                "cross": _feed(
                    row, "SPOPEREK", "EDSPOPEREK", "DOWNPOPER", "UPPOPER", "мм/об"
                ),
            },
            max_part_diameter=_value(row, "D_MAX_STAN", "мм"),
            max_part_diameter_support=_value(row, "D_MAX_SUP", "мм"),
            max_part_length=length,
            table_width=None,
            table_length=None,
            tool_height=_value(row, "H_VUSOTA_R", "мм"),
            max_drill=None,
            # Длина обработки задаёт ход по Z токарного станка.
            workspace=(None, None, length),
            **common,
        )
    if kind == "milling":
        return MachinePassport(
            rpm=_speed(row, ("NSHP_GOR", "NSHP_VER"), ("EDNSHP_GOR", "EDNSHP_VER")),
            feeds={
                "longitudinal": _feed(
                    row, "SPRODOL", "EDSPRODOL", "DOWNPROD", "UPPROD", "мм/мин"
                ),
                "cross": _feed(
                    row, "SPOPEREK", "EDSPOPEREK", "DOWNPOPER", "UPPOPER", "мм/мин"
                ),
                "vertical": _feed(
                    row, "SVERT", "EDSVERT", "DOWNVER", "UPVER", "мм/мин"
                ),
            },
            max_part_diameter=None,
            max_part_diameter_support=None,
            max_part_length=None,
            table_width=_value(row, "D_MAX_STAN", "мм"),
            table_length=_value(row, "D_MAX_SUP", "мм"),
            tool_height=_value(row, "H_VUSOTA_R", "мм"),
            max_drill=None,
            workspace=(
                _value(row, "DISPLACEMENTX", "мм"),
                _value(row, "DISPLACEMENTY", "мм"),
                _value(row, "DISPLACEMENTZ", "мм"),
            ),
            **common,
        )
    if kind == "drilling":
        return MachinePassport(
            rpm=_speed(row, ("NSHP_GOR",), ("EDNSHP_GOR",)),
            feeds={
                "longitudinal": _feed(
                    row, "SPRODOL", "EDSPRODOL", "DOWNPROD", "UPPROD", "мм/об"
                )
            },
            max_part_diameter=None,
            max_part_diameter_support=None,
            max_part_length=None,
            table_width=_value(row, "D_MAX_STAN", "мм"),
            table_length=_value(row, "D_MAX_SUP", "мм"),
            tool_height=None,
            max_drill=_value(row, "MAXD_DRILL", "мм"),
            workspace=(None, None, None),
            **common,
        )
    return MachinePassport(
        rpm=_speed(row, ("NSHP_GOR", "NIZD"), ()),
        feeds={
            "longitudinal": _feed(
                row, "PRODPODACHI", "EDPRODPODACHI", "DOWNPROD", "UPPROD", "м/мин"
            )
        },
        max_part_diameter=_value(row, "DIZDMAX", "мм"),
        max_part_diameter_support=None,
        max_part_length=_value(row, "LIZDMAX", "мм"),
        table_width=None,
        table_length=None,
        tool_height=None,
        max_drill=None,
        workspace=(None, None, None),
        **common,
    )


def value_fields(value: Value | None) -> dict[str, str] | None:
    return (
        {"value": trim(value.value), "unit": value.unit, "column": value.column}
        if value is not None
        else None
    )


def _series_fields(series: Series | None) -> dict[str, Any] | None:
    if series is None:
        return None
    return {
        "min": trim(series.minimum) if series.minimum is not None else None,
        "max": trim(series.maximum) if series.maximum is not None else None,
        "steps": [trim(value) for value in series.values],
        "unit": series.unit,
        "columns": list(series.columns),
        "text": series.text,
        "stepped": series.stepped,
    }


def passport_fields(passport: MachinePassport) -> dict[str, Any]:
    """Технические поля паспорта для хранения в привязке и показа в карточке."""
    return {
        "kind": passport.kind,
        "table": passport.table,
        "row_key": passport.row_key,
        "model": passport.model,
        "group": passport.group,
        "power_kw": value_fields(passport.power_kw),
        "efficiency": value_fields(passport.efficiency),
        "cutting_force": value_fields(passport.cutting_force),
        "rpm": _series_fields(passport.rpm),
        "feeds": {
            name: _series_fields(series) for name, series in passport.feeds.items()
        },
        "max_part_diameter_mm": value_fields(passport.max_part_diameter),
        "max_part_diameter_support_mm": value_fields(
            passport.max_part_diameter_support
        ),
        "max_part_length_mm": value_fields(passport.max_part_length),
        "table_width_mm": value_fields(passport.table_width),
        "table_length_mm": value_fields(passport.table_length),
        "tool_height_mm": value_fields(passport.tool_height),
        "max_drill_mm": value_fields(passport.max_drill),
        "workspace_mm": {
            axis: value_fields(value)
            for axis, value in zip("xyz", passport.workspace, strict=True)
        },
    }


def field_path(fields: Mapping[str, Any], path: str) -> Any:
    """Поле паспорта по пути вида ``rpm.max`` или ``workspace_mm.x``."""
    node: Any = fields
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def field_number(fields: Mapping[str, Any], path: str) -> Decimal | None:
    """Число поля паспорта: величина берётся из ``value``, ряд — из границы."""
    node = field_path(fields, path)
    if isinstance(node, Mapping):
        node = node.get("value")
    return number(node) if isinstance(node, (int, float, str)) else None


def field_text(fields: Mapping[str, Any], path: str) -> tuple[str, str] | None:
    """Значение поля с единицей для показа: ряд — границы, величина — число."""
    node = field_path(fields, path)
    if not isinstance(node, Mapping):
        return None
    if "steps" in node:
        low, high = node.get("min"), node.get("max")
        if low is None or high is None:
            return None
        if low == high:
            text = str(low)
        elif node.get("stepped"):
            text = f"{low}…{high} ({len(node['steps'])} ст.)"
        else:
            text = f"{low}…{high}"
        return text, str(node.get("unit") or "")
    if node.get("value") is None:
        return None
    return str(node["value"]), str(node.get("unit") or "")


@dataclass(frozen=True)
class ResolvedLimit:
    value: Decimal | None
    source: str | None


def resolve_limits(
    project: Mapping[str, Decimal | None], fields: Mapping[str, Any]
) -> dict[str, ResolvedLimit]:
    """Подтверждённое значение станка → паспорт модели ADEM → пусто."""
    label = f"ADEM · {fields.get('table')} · {fields.get('model')}"
    resolved: dict[str, ResolvedLimit] = {}
    for name, path in PROJECT_FIELDS.items():
        own = project.get(name)
        if own is not None:
            resolved[name] = ResolvedLimit(own, "project")
            continue
        bound = field_number(fields, path)
        resolved[name] = ResolvedLimit(bound, None if bound is None else label)
    return resolved


def passport_rows(kind: str, tables: Mapping[str, Sequence[Row]]) -> list[Row]:
    return list(tables.get(PASSPORT_TABLES[kind].casefold(), ()))


def suggest_passports(
    kind: str, tables: Mapping[str, Sequence[Row]], name: str
) -> list[Row]:
    """Паспорта группы, чья модель совпадает с последним словом названия."""
    from app.adem90.compare import model_key

    key = model_key(name.rsplit(" ", 1)[-1])
    return [
        row
        for row in passport_rows(kind, tables)
        if key and model_key(row.get("MODEL_TIP")) == key
    ]
