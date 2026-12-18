"""Качество нормализованного пакета: единицы и незаполненные обязательные поля.

Проверка работает по любой таблице выгрузки: нужны имя, список колонок и
строки. Единица считается известной, если она входит в словарь проекта.
"""

from collections.abc import Iterable, Sequence
from typing import Any

KNOWN_UNITS = frozenset(
    unit.upper()
    for unit in (
        "HB",
        "HRC",
        "HRCЭ",
        "HRA",
        "HV",
        "HS",
        "МПа",
        "MPA",
        "кгс/мм2",
        "кгс/мм²",
        "кгс",
        "Н",
        "кН",
        "об/мин",
        "мм/об",
        "мм/зуб",
        "мм/мин",
        "мм/ход",
        "мм/дв.ход",
        "м/мин",
        "м/с",
        "кВт",
        "Вт",
        "г/см3",
        "г/см³",
        "кг/м",
        "кг",
        "г",
        "мм",
        "см",
        "м",
        "дм",
        "дм2",
        "мин",
        "с",
        "шт",
        "%",
        "°",
        "град",
    )
)

REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "MATMAIN": ("RO", "PROCHNOST", "MATKOEFOBR"),
    "OBORPTOK": ("ND_MOSHNOS", "D_MAX_STAN"),
    "OBORPFREZ": ("ND_MOSHNOS",),
    "OBORPDRIL": ("ND_MOSHNOS",),
    "rerez_turn": ("D", "So", "V"),
    "rerez_frez": ("D", "t", "V", "Sm"),
    "rerez_drill": ("D", "V", "n", "So", "Sm"),
}
REQUIRED_FIELDS_BY_NAME = {
    name.casefold(): fields for name, fields in REQUIRED_FIELDS.items()
}


def _columns(
    columns: Sequence[Any],
) -> list[str]:
    names: list[str] = []
    for column in columns:
        names.append(column["name"] if isinstance(column, dict) else str(column))
    return names


def unknown_units(
    tables: Iterable[tuple[str, str, Sequence[Any], Sequence[Sequence[Any]]]],
) -> list[dict[str, Any]]:
    """Единицы из колонок «ED…», которых нет в словаре проекта."""
    result: list[dict[str, Any]] = []
    for source, name, columns, rows in tables:
        names = _columns(columns)
        for position, column in enumerate(names):
            if not column.upper().startswith("ED"):
                continue
            values = {
                str(row[position])
                for row in rows
                if len(row) > position and row[position]
            }
            for unit in sorted(values):
                if unit.strip().upper() not in KNOWN_UNITS:
                    result.append(
                        {
                            "source": source,
                            "table": name,
                            "column": column,
                            "unit": unit,
                            "rows": sum(
                                1
                                for row in rows
                                if len(row) > position and row[position] == unit
                            ),
                        }
                    )
    return result


def missing_required(
    tables: Iterable[tuple[str, str, Sequence[Any], Sequence[Sequence[Any]]]],
) -> list[dict[str, Any]]:
    """Строки ключевых таблиц без значения в обязательном поле."""
    result: list[dict[str, Any]] = []
    for source, name, columns, rows in tables:
        fields = REQUIRED_FIELDS_BY_NAME.get(name.casefold())
        if not fields:
            continue
        names = _columns(columns)
        for field in fields:
            if field not in names:
                result.append(
                    {"source": source, "table": name, "column": field, "rows": None}
                )
                continue
            position = names.index(field)
            empty = sum(
                1
                for row in rows
                if len(row) <= position or row[position] is None or row[position] == ""
            )
            if empty:
                result.append(
                    {"source": source, "table": name, "column": field, "rows": empty}
                )
    return result
