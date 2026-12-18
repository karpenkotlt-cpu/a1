"""Заготовка из круглого проката по ADEM: 00000341–00000343 и CalculateMZ.

Последовательность воспроизводит сценарий ``Service_zagatovka.ini``:

1. диаметр — припуск из ``PripuskZagotovki`` по точности проката, установке,
   диапазону диаметра и диапазону длины детали; добавка на шлифование — из
   ``PripuskZagotovkiShlif``; расчётный минимум приводится к номиналу
   сортированного ряда ``diametr_prut.txt`` (строго больше минимума);
2. длина — ширина реза и припуск на зажим из ``PripuskZagotovkiDlina``,
   торцевой припуск из ``PripuskZagotovkiDlina_el``, допуск на длину — из
   ``dopuskZagotovki``;
3. материальное нормирование по 00000343 — количество деталей из прутка с
   зажимом, остатки, масса заготовки и две нормы расхода.

Формулы сохраняют исходную арифметику ADEM (деление нацело для количества
деталей, площадь сечения в см², множитель единицы измерения массы).
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.adem90.compare import number
from app.domain.engine.stock_procurement import bar_piece_capacity

Row = Mapping[str, Any]
Rows = Sequence[Row]

SERVICE_SOURCE = "GMD/BASE/Service.mdb"
# Границы применимости алгоритмов ADEM.
MAX_PART_DIAMETER_MM = Decimal("260")
MAX_PART_LENGTH_MM = Decimal("2000")
MAX_BAR_DIAMETER_MM = Decimal("490")
# Коды ЕВ массы из 00000343: 163 — тонна (×1000 к кг), 168 — грамм (×0.001).
EB_MULTIPLIERS = {163: Decimal("1000"), 168: Decimal("0.001")}


class BlankDataError(ValueError):
    """Данных ADEM не хватает для расчёта; текст безопасен для API."""


def _column(row: Row, name: str) -> Decimal | None:
    for key, value in row.items():
        if str(key).casefold() == name.casefold():
            return number(value)
    return None


def _source_row(table: str, kod_id: Any) -> str:
    return f"ADEM · Service.mdb · {table} · KOD_ID {kod_id}"


def _first(rows: Rows, predicate: Callable[[Row], bool], error: str) -> Row:
    for row in rows:
        if predicate(row):
            return row
    raise BlankDataError(error)


def _find(
    rows: Rows, columns: Mapping[str, Any], error: str
) -> tuple[Row, Decimal]:
    """Строка, где все колонки равны заданным значениям, и её ключ."""
    row = _first(
        rows,
        lambda item: all(
            _column(item, name) == number(value)
            for name, value in columns.items()
        ),
        error,
    )
    return row, number(row.get("kod_id")) or Decimal("0")


# Диапазоны алгоритмов: индекс — верхняя граница «до … включительно».
DIAMETER_BANDS: tuple[Decimal, ...] = (
    Decimal("30"),
    Decimal("50"),
    Decimal("80"),
    Decimal("120"),
    Decimal("180"),
    Decimal("260"),
)
LENGTH_BANDS: tuple[Decimal, ...] = (
    Decimal("120"),
    Decimal("260"),
    Decimal("500"),
    Decimal("800"),
    Decimal("1250"),
    Decimal("2000"),
)
# Колонки длины PripuskZagotovki в исходном написании ADEM.
LENGTH_COLUMNS: tuple[str, ...] = (
    "L120",
    "l260",
    "L500",
    "L800",
    "L1250",
    "L2000",
)
# Диапазон А диаметра проката в 00000342.
BAR_DIAMETER_BANDS: tuple[Decimal, ...] = (
    Decimal("10"),
    Decimal("20"),
    Decimal("30"),
    Decimal("80"),
    Decimal("150"),
    Decimal("200"),
    Decimal("260"),
    Decimal("300"),
    Decimal("400"),
    Decimal("490"),
)
# Диапазон допуска длины заготовки в 00000342.
TOLERANCE_LENGTH_COLUMNS: tuple[str, ...] = (
    "L300",
    "L600",
    "L1000",
    "L5000",
)
TOLERANCE_DIAMETER_BANDS: tuple[Decimal, ...] = (
    Decimal("50"),
    Decimal("70"),
    Decimal("100"),
    Decimal("130"),
    Decimal("160"),
)


def _band(value: Decimal, bands: tuple[Decimal, ...]) -> Decimal:
    for upper in bands:
        if value <= upper:
            return upper
    raise BlankDataError(
        f"Значение {value} выходит за диапазон до {bands[-1]}."
    )


def _length_column(length_mm: Decimal) -> str:
    return LENGTH_COLUMNS[
        next(
            index
            for index, upper in enumerate(LENGTH_BANDS)
            if length_mm <= upper
        )
    ]


@dataclass(frozen=True)
class BlankRequest:
    """Входы сценария Service_zagatovka.ini."""

    part_diameter_mm: Decimal
    part_length_mm: Decimal
    density_g_cm3: Decimal
    bar_length_mm: Decimal | None = None
    # Точность проката: 0 — повышенная, 1 — обычная.
    tip_prokat: int = 1
    # Установка: 0 — в центрах, 1 — в патроне.
    ust: int = 0
    # Метод резки: 0 — дисковая пила, 1 — токарный станок и т.д.
    tip_rez: int = 0
    # Вид сортамента: 0 — прутковый материал.
    vid_sort: int = 0
    # Добавка на шлифование заготовок (флажок сценария).
    shlif: bool = False
    tip_shlif: int = 0
    # Код единицы измерения массы (ЕВ): None — кг.
    eb_code: int | None = None


@dataclass(frozen=True)
class BlankResult:
    """Расчёт заготовки и материальное нормирование по ADEM."""

    # Диаметр
    allowance_mm: Decimal
    min_diameter_mm: Decimal
    sorted_diameter_mm: Decimal
    # Длина
    end_allowance_mm: Decimal
    length_mm: Decimal
    length_tolerance_mm: Decimal | None
    cut_width_mm: Decimal
    clamp_allowance_mm: Decimal
    # Раскрой
    pieces_per_bar: int | None
    pieces_per_bar_no_clamp: int | None
    total_remainder_mm: Decimal | None
    free_remainder_mm: Decimal | None
    # Массы (кг, если ЕВ не задана)
    section_area_cm2: Decimal
    blank_mass_kg: Decimal
    norm_with_remainder_kg: Decimal | None
    norm_without_remainder_kg: Decimal
    # Основание каждой величины: «ADEM · Service.mdb · таблица · KOD_ID n».
    sources: dict[str, str] = field(default_factory=dict)


def _diameter_part(
    request: BlankRequest, tables: Mapping[str, Rows]
) -> dict[str, Any]:
    """00000341: припуск, расчётный минимум и номинал сортированного ряда."""
    if not 0 < request.part_diameter_mm <= MAX_PART_DIAMETER_MM:
        raise BlankDataError(
            "Диаметр детали должен быть в границах алгоритма ADEM: "
            f"до {MAX_PART_DIAMETER_MM} мм."
        )
    if not 0 < request.part_length_mm <= MAX_PART_LENGTH_MM:
        raise BlankDataError(
            "Длина детали должна быть в границах алгоритма ADEM: "
            f"до {MAX_PART_LENGTH_MM} мм."
        )
    band = _band(request.part_diameter_mm, DIAMETER_BANDS)
    row, key = _find(
        tables["pripuskzagotovki"],
        {"tip_prokat": request.tip_prokat, "ust": request.ust, "D": band},
        "Нет строки припуска для сочетания точности проката, установки "
        "и диаметра детали.",
    )
    allowance = _column(row, _length_column(request.part_length_mm))
    if allowance is None:
        raise BlankDataError(
            "Нет припуска на диаметр для диапазона длины детали."
        )
    source = _source_row("PripuskZagotovki", key)
    result: dict[str, Any] = {
        "allowance": allowance,
        "sources": {"allowance_mm": source},
    }
    if request.shlif:
        shlif_row, shlif_key = _find(
            tables["pripuskzagotovkishlif"],
            {"D": band, "tip_shlif": request.tip_shlif},
            "Нет строки припуска на шлифование для этого диаметра.",
        )
        add = _column(shlif_row, _length_column(request.part_length_mm))
        if add is None:
            raise BlankDataError(
                "Нет добавки на шлифование для диапазона длины детали."
            )
        allowance += add
        result["allowance"] = allowance
        result["sources"]["grinding_allowance_mm"] = _source_row(
            "PripuskZagotovkiShlif", shlif_key
        )
    result["min_diameter"] = allowance + request.part_diameter_mm
    return result


def sorted_diameter(minimum: Decimal, diameters: Sequence[Decimal]) -> Decimal:
    """Номинал ряда diametr_prut.txt: первое значение строго больше минимума."""
    for diameter in diameters:
        if diameter > minimum:
            return diameter
    raise BlankDataError(
        "В ряде диаметров проката нет номинала больше расчётного минимума."
    )


def _length_part(
    request: BlankRequest, sorted_diameter_mm: Decimal, tables: Mapping[str, Rows]
) -> dict[str, Any]:
    """00000342: рез, зажим, торцевой припуск и допуск на длину."""
    if sorted_diameter_mm > MAX_BAR_DIAMETER_MM:
        raise BlankDataError(
            "Диаметр проката выходит за границу ветви длины ADEM: "
            f"до {MAX_BAR_DIAMETER_MM} мм."
        )
    band = _band(sorted_diameter_mm, BAR_DIAMETER_BANDS)
    row, key = _find(
        tables["pripuskzagotovkidlina"],
        {"A": band, "tip_reza": request.tip_rez, "vid_sort": request.vid_sort},
        "Нет строки реза и зажима для сочетания диаметра проката, "
        "метода резки и вида сортамента.",
    )
    cut = _column(row, "B")
    clamp = _column(row, "Lzagh")
    if cut is None or clamp is None:
        raise BlankDataError("Строка реза и зажима заполнена не полностью.")
    sources = {
        "cut_width_mm": _source_row("PripuskZagotovkiDlina", key),
        "clamp_allowance_mm": _source_row("PripuskZagotovkiDlina", key),
    }
    # Диапазон длины детали: 0 — до 1000 мм, 1 — до 5000, 2 — свыше.
    length_band = 0 if request.part_length_mm <= 1000 else (
        1 if request.part_length_mm <= 5000 else 2
    )
    el_row, el_key = _find(
        tables["pripuskzagotovkidlina_el"],
        {"A": band, "L": length_band, "vid_sort": request.vid_sort},
        "Нет торцевого припуска для этого диаметра и длины детали.",
    )
    end_allowance = _column(el_row, "2a")
    if end_allowance is None:
        raise BlankDataError("Торцевой припуск в строке не заполнен.")
    sources["end_allowance_mm"] = _source_row("PripuskZagotovkiDlina_el", el_key)
    length = end_allowance + request.part_length_mm
    # Допуск на длину заготовки.
    tolerance = None
    try:
        column = TOLERANCE_LENGTH_COLUMNS[
            next(
                index
                for index, limit in enumerate((300, 600, 1000), start=1)
                if length <= limit
            )
            - 1
        ]
    except StopIteration:
        column = "L5000"
    tol_band = _band(sorted_diameter_mm, TOLERANCE_DIAMETER_BANDS)
    tol_row, tol_key = _find(
        tables["dopuskzagotovki"],
        {"D": tol_band},
        "Нет допуска на длину заготовки для этого диаметра.",
    )
    tolerance = _column(tol_row, column)
    if tolerance is not None:
        sources["length_tolerance_mm"] = _source_row("dopuskZagotovki", tol_key)
    return {
        "cut": cut,
        "clamp": clamp,
        "end_allowance": end_allowance,
        "length": length,
        "tolerance": tolerance,
        "sources": sources,
    }


def select_round_blank(
    request: BlankRequest,
    tables: Mapping[str, Rows],
    bar_diameters: Sequence[Decimal],
) -> BlankResult:
    """Полный расчёт заготовки по 00000341–00000343.

    ``tables`` — таблицы Service.mdb (ключи в нижнем регистре),
    ``bar_diameters`` — значения diametr_prut.txt по возрастанию.
    """
    tables = {str(name).casefold(): rows for name, rows in tables.items()}
    keys = (
        "pripuskzagotovki",
        "pripuskzagotovkishlif",
        "pripuskzagotovkidlina",
        "pripuskzagotovkidlina_el",
        "dopuskzagotovki",
    )
    missing = [name for name in keys if name not in tables]
    if missing:
        raise BlankDataError(f"Нет таблиц пакета: {', '.join(missing)}.")
    diameter = _diameter_part(request, tables)
    sorted_d = sorted_diameter(diameter["min_diameter"], bar_diameters)
    length = _length_part(request, sorted_d, tables)
    ev = (
        EB_MULTIPLIERS[request.eb_code]
        if request.eb_code in EB_MULTIPLIERS
        else Decimal("1")
    )
    area = Decimal(str(math.pi)) / Decimal("4") * (sorted_d / Decimal("10")) ** 2
    # Масса: площадь (см²) × длина (мм → см) × плотность / 1000 × ЕВ.
    mass_factor = area * request.density_g_cm3 / Decimal("1000")
    blank_mass = length["length"] / Decimal("10") * mass_factor * ev
    pitch = length["length"] + length["cut"]
    pieces = pieces_no_clamp = total = free = None
    norm_with = None
    if request.bar_length_mm is not None:
        bar = request.bar_length_mm
        usable = bar - length["clamp"]
        # Количество деталей: деление нацело, как в 00000343.
        pieces = bar_piece_capacity(bar, pitch, length["clamp"]) if pitch > 0 else 0
        pieces_no_clamp = bar_piece_capacity(bar, pitch, Decimal(0)) if pitch > 0 else 0
        total = bar - Decimal(pieces) * pitch
        free = max(Decimal(0), usable - Decimal(pieces) * pitch)
        # Норма расхода с остатком: масса прутка, делённая на детали.
        norm_with = (
            bar / Decimal("10") * mass_factor * ev / Decimal(pieces)
            if pieces > 0
            else None
        )
    # Норма без остатка: заготовка плюс вклад реза в исходной единице массы.
    norm_without = blank_mass + length["cut"] / Decimal("10") * mass_factor
    sources: dict[str, str] = {
        **diameter["sources"],
        **length["sources"],
        "sorted_diameter_mm": "ADEM · GMD/INI/Service/diametr_prut.txt",
        "section_area_cm2": "ADEM · 00000343.alg",
        "blank_mass_kg": "ADEM · 00000343.alg · CalculateMZ",
        "norm_with_remainder_kg": "ADEM · 00000343.alg",
        "norm_without_remainder_kg": "ADEM · 00000343.alg",
        "pieces_per_bar": "ADEM · 00000343.alg",
    }
    return BlankResult(
        allowance_mm=diameter["allowance"],
        min_diameter_mm=diameter["min_diameter"],
        sorted_diameter_mm=sorted_d,
        end_allowance_mm=length["end_allowance"],
        length_mm=length["length"],
        length_tolerance_mm=length["tolerance"],
        cut_width_mm=length["cut"],
        clamp_allowance_mm=length["clamp"],
        pieces_per_bar=pieces,
        pieces_per_bar_no_clamp=pieces_no_clamp,
        total_remainder_mm=total,
        free_remainder_mm=free,
        section_area_cm2=area,
        blank_mass_kg=blank_mass,
        norm_with_remainder_kg=norm_with,
        norm_without_remainder_kg=norm_without,
        sources=sources,
    )


def round_kg(value: Decimal | None) -> Decimal | None:
    """Масса в килограммах с тремя знаками — точность контрольных случаев."""
    if value is None:
        return None
    return value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
