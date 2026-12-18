"""Токарные режимы ADEM: табличный подбор и стандартный расчёт с To.

Табличный метод повторяет ``REREZ CHOICE/RerezTurnSelect.alg``: выбор строки
``rerez_turn`` по группе материала, группе перехода и диаметру, поправки из
``poprav_koef_turn_*``, скорость с округлением и приведение подачи и оборотов
к дискретным рядам паспорта станка (``FindDiskr.alg`` / ``CheckShpindle.alg``).

Стандартный метод повторяет цепочку ``00000200.alg`` → ``00000202.alg``
(подача по ``rerezS1.txt`` с поправками и паспортной ступенью) →
``00000203.alg`` → ``Raschet_V_1/2.alg`` (скорость по ``rerezV1.txt`` с
коэффициентами Kmv, Kpv, Kiv, Kfiv), обороты с корректировкой по ряду
шпинделя (``CheckShpindle.alg``), проверку мощности по ``Raschet_P/N.alg``
(``rerezP1.txt``, ``rerezP8.txt``) и основное время по ``Raschet_rr_to.alg``.

Этап 3 покрывает подтверждённую ветвь «черновое наружное точение» сталей;
другие виды и материалы возвращают явный отказ с причиной.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.adem90.compare import number

Row = Mapping[str, Any]
Rows = Sequence[Row]

REREZ_TABL_SOURCE = "GMD/BASE/CommonBase/rerez_tabl.mdb"
PI = Decimal(str(math.pi))
# ROUND ADEM воспроизводится округлением к ближайшему: контрольные значения
# алгоритмов (81; 486) совпадают при таком округлении.
_ONE = Decimal("1")


class TurningDataError(ValueError):
    """Данных ADEM не хватает для расчёта; текст безопасен для API."""


def _half_up(value: Decimal) -> Decimal:
    return value.quantize(_ONE, rounding=ROUND_HALF_UP)


def _clean(text: Any) -> str:
    return str(text or "").strip()


def _decimal(value: Any) -> Decimal:
    parsed = number(value)
    if parsed is None:
        raise TurningDataError(f"Не число в данных ADEM: «{value}».")
    return parsed


# ---- ряды паспорта: FindDiskr и CheckShpindle ------------------------------


@dataclass(frozen=True)
class PassportSeries:
    """Ряд значений паспорта: дискретные ступени или границы диапазона."""

    values: tuple[Decimal, ...]
    stepped: bool

    @property
    def minimum(self) -> Decimal:
        return self.values[0]

    @property
    def maximum(self) -> Decimal:
        return self.values[-1]


def find_diskr(series: Sequence[Decimal], target: Decimal) -> Decimal:
    """Ступень ряда не выше запрошенной величины (FindDiskr.alg).

    Ряд должен быть возрастающим. Величина ниже первой ступени даёт первую
    ступень, выше последней — последнюю; точное совпадение сохраняется.
    """
    if not series:
        raise TurningDataError("Пустой дискретный ряд паспорта станка.")
    last = Decimal("0")
    current = series[0]
    for value in series:
        current = value
        if last <= target < current:
            return current if last == 0 else last
        last = current
    return current


def _clamp(value: Decimal, series: PassportSeries) -> Decimal:
    return min(max(value, series.minimum), series.maximum)


def _corrected(value: Decimal, series: PassportSeries) -> Decimal:
    """CheckShpindle/GetDiskrRR_S: ступень для дискретного, границы для
    бесступенчатого ряда."""
    if series.stepped:
        return find_diskr(series.values, value)
    return _clamp(value, series)


# ---- текстовые таблицы ADEM: ChoiceDigitFromTable -------------------------


def _first_cell(line: str) -> str:
    """Первое слово строки — семантика TrimStr алгоритмов ADEM.

    ``TrimStr str 5 cell rest`` выделяет первое слово до пробела: значения
    вроде «Получистовая» или «HRCэ» длиннее ширины, но читаются целиком.
    """
    parts = line.split()
    return parts[0] if parts else ""


def _row_cells(line: str, count: int) -> list[str]:
    """Слова столбцов строки: первое слово и слова после каждой «|»."""
    cells = [_first_cell(line)]
    tail = line
    for _ in range(count - 1):
        position = tail.find("|")
        if position < 0:
            break
        tail = tail[position + 1 :]
        cells.append(_first_cell(tail))
    return cells


def _read_cell(line: str, position: int) -> str:
    """Значение столбца: символы от позиции до пробела (как в ADEM)."""
    index = position + 1
    result: list[str] = []
    while index < len(line) and line[index] != " ":
        result.append(line[index])
        index += 1
    return "".join(result).strip()


def choice_digit_from_table(
    lines: Sequence[str],
    *,
    row_value: Decimal,
    column_value: Decimal,
    first_row: int,
    last_row: int,
) -> str:
    """ChoiceDigitFromTable.alg: ячейка на пересечении строки и столбца.

    Строка ищется по первому столбцу (первое значение не меньше заданного),
    столбец — по заголовку пятой строки (первое значение не меньше заданного).
    Нумерация строк — исходная нумерация файла ADEM, начиная с единицы.
    """
    if len(lines) < 5:
        raise TurningDataError("Таблица ADEM короче заголовка.")
    if not 1 <= first_row <= last_row <= len(lines):
        raise TurningDataError("Диапазон строк таблицы ADEM задан неверно.")
    row = lines[last_row - 1]
    for index in range(first_row - 1, last_row):
        candidate = number(_first_cell(lines[index]))
        if candidate is not None and row_value <= candidate:
            row = lines[index]
            break
    header = lines[4]
    position = header.find("|")
    if position < 0:
        raise TurningDataError("В таблице ADEM нет разделителя столбцов.")
    column = -1
    scanning = header
    while position >= 0:
        scanning = scanning[:position] + " " + scanning[position + 1 :]
        limit = number(_read_cell(scanning, position))
        if limit is not None and column_value <= limit:
            column = position
            break
        position = scanning.find("|")
    if column < 0:
        raise TurningDataError("Значение выше последнего столбца таблицы ADEM.")
    return _read_cell(row, column)


def _number_cell(cell: str) -> Decimal:
    value = number(cell)
    if value is None:
        raise TurningDataError(
            f"Пустая или текстовая ячейка таблицы ADEM: «{cell}»."
        )
    return value


def _bracket(text: str) -> Decimal | None:
    """Число в скобках («без корки (1)») — семантика ChoiceTextInBracket."""
    start = text.rfind("(")
    if start < 0:
        return None
    end = text.find(")", start)
    return number(text[start + 1 : end if end > 0 else len(text)])


# ---- группа перехода и группа материала табличного подбора ----------------

# (вид, подвид) → группа rerez_turn по RerezTurnSelect.alg.
TURN_GROUPS: dict[tuple[str, str], tuple[int, str]] = {
    ("черновое наружное точение", "наружная"): (1, "Черновое точение"),
    ("получистовая", "наружная"): (2, "Получистовое точение"),
    ("чистовая", "наружная"): (3, "Чистовое точение"),
    ("тонкое (алмазное) точение", "наружная"): (4, "Тонкое точение"),
    ("прорезание пазов", "наружная"): (5, "Прорезка"),
    ("фасонное точение", "наружная"): (6, "Фасонное точение"),
    ("черновое растачивание", "внутренняя"): (7, "Черновое растачивание"),
    ("получистовая", "внутренняя"): (8, "Получистовое растачивание"),
    ("чистовая", "внутренняя"): (9, "Чистовое растачивание"),
    ("прорезание пазов", "внутренняя"): (10, "Прорезка растачиванием"),
    ("фасонное точение", "внутренняя"): (11, "Фасонное растачивание"),
    ("подрезка торца", "нечерновая подрезка торца"): (
        12,
        "Нечерновая подрезка торца",
    ),
    ("подрезка торца", "черновая подрезка торца"): (
        13,
        "Черновая подрезка торца",
    ),
    ("отрезание", "наружная"): (14, "Отрезание"),
}
DEFAULT_OPERATION = "черновое наружное точение"

# Соответствие группы материала MATMAIN → группе таблицы rerez_turn.
# Большинство групп NAMEGROUPMAT не имеют собственных строк rerez_turn:
# строки собраны по укрупнённым группам. Соответствие зафиксировано по
# дереву групп ADEM (NAMEGROUPMAT / NAMEGROUPMATETALON) и подлежит
# утверждению технологом — результат помечается признаком mapped.
TURN_TABLE_GROUPS: dict[int, int] = {
    7: 7,    # алюминиевые деформируемые → Алюминиевые сплавы
    8: 7,    # алюминиевые литейные → Алюминиевые сплавы
    11: 11,  # сплавы меди → Сплавы меди
    12: 11,  # медно-никелевые → Сплавы меди
    14: 14,  # титановые → Титановые сплавы
    16: 16,  # высокопрочные → Стали высокопрочные
    17: 17,  # жаропрочные никелевые → Стали жаропрочные
    18: 38,  # конструкционные повышенной обрабатываемости → углеродистые
    19: 22,  # коррозионно-стойкие → нержавеющие жаростойкие
    20: 20,  # легированные → Стали легированные
    21: 20,  # легированные конструкционные → Стали легированные
    22: 22,  # нержавеющие жаростойкие → своя группа
    23: 23,  # нержавеющие хромоникелевые → своя группа
    24: 20,  # низколегированные конструкционные → Стали легированные
    25: 20,  # подшипниковые → Стали легированные
    26: 20,  # рессорно-пружинные → Стали легированные
    27: 38,  # углеродистые инструментальные → углеродистые
    28: 38,  # углеродистые качественные → углеродистые
    29: 38,  # углеродистые обыкновенного качества → углеродистые
    30: 38,  # электротехнические → углеродистые
    32: 36,  # чугуны ковкие → Чугуны
    33: 36,  # чугуны серые → Чугуны
    71: 20,  # стали для отливок → Стали легированные
    72: 20,  # быстрорежущие → Стали легированные
    73: 20,  # инструментальные штамповые → Стали легированные
    74: 20,  # инструментальные легированные → Стали легированные
}


def table_group(
    matmain_group_id: int, available_groups: Sequence[int]
) -> tuple[int, str]:
    """Группа rerez_turn для группы материала MATMAIN.

    Точное совпадение, затем утверждаемое соответствие TURN_TABLE_GROUPS,
    иначе отказ с причиной.
    """
    if matmain_group_id in available_groups:
        return matmain_group_id, "exact"
    mapped = TURN_TABLE_GROUPS.get(matmain_group_id)
    if mapped is not None and mapped in available_groups:
        return mapped, "mapped"
    raise TurningDataError(
        "Для группы материала MATMAIN "
        f"{matmain_group_id} нет строк rerez_turn и утверждённого соответствия."
    )


def _rows_from(rows: Rows, column: str, minimum: Decimal | None) -> list[Row]:
    """Строки со значением колонки не меньше заданного, по возрастанию."""
    if minimum is None:
        return []
    matched = [
        row
        for row in rows
        if (value := number(row.get(column))) is not None and value >= minimum
    ]
    return sorted(matched, key=lambda row: number(row.get(column)) or _ONE)


def _column_equal(row: Row, name: str, value: Any) -> bool:
    for key, cell in row.items():
        if str(key).casefold() == name.casefold():
            if isinstance(value, str):
                return _clean(cell).casefold() == value.casefold()
            return number(cell) == number(value)
    return False


def _correction(
    tables: Mapping[str, Rows], table_name: str, **columns: Any
) -> tuple[Decimal | None, str]:
    rows = tables.get(table_name, ())
    for row in rows:
        if all(
            _column_equal(row, name, value) for name, value in columns.items()
        ):
            kod = number(row.get("kod_id"))
            return number(row.get("koeff")), (
                f"ADEM · rerez_tabl.mdb · {table_name} · KOD_ID {kod}"
            )
    return None, f"ADEM · rerez_tabl.mdb · {table_name}"


# ---- табличный подбор (RerezTurnSelect.alg) --------------------------------


@dataclass(frozen=True)
class TabularResult:
    group_id: int
    group_title: str
    row_kod_id: int
    row_d_mm: Decimal
    recommended_so_mm: Decimal
    recommended_v_m_min: Decimal
    recommended_n_rpm: Decimal
    corrections: tuple[tuple[str, Decimal, str], ...]
    koeff: Decimal
    # Принятый режим после ступеней подач и оборотов паспорта.
    accepted_so_mm: Decimal | None
    accepted_n_rpm: Decimal | None
    accepted_v_m_min: Decimal | None
    notes: tuple[str, ...] = ()


def tabular_turning_mode(
    *,
    operation: str,
    suboperation: str,
    diameter_mm: Decimal,
    tables: Mapping[str, Rows],
    matmain_group_id: int,
    strength_mpa: Decimal | None,
    hardness_hb: Decimal | None,
    hardness_hrc: Decimal | None,
    machinability: Decimal | None,
    tool_material: str,
    tool_life_min: Decimal,
    main_angle_deg: Decimal,
    blank_kind: str,
    rigidity: str,
    feed_series: PassportSeries | None,
    rpm_series: PassportSeries | None,
) -> TabularResult:
    """Табличный подбор режима по rerez_turn с поправками и паспортом."""
    tables = {str(name).casefold(): rows for name, rows in tables.items()}
    group = TURN_GROUPS.get((operation.casefold(), suboperation.casefold()))
    if group is None:
        known = ", ".join(sorted({key[0] for key in TURN_GROUPS}))
        raise TurningDataError(
            f"Вид обработки «{operation}» не входит в группы табличного "
            f"подбора ADEM. Доступны: {known}."
        )
    group_id, group_title = group
    turn = tables.get("rerez_turn", ())
    if not turn:
        raise TurningDataError("Нет таблицы rerez_turn в пакете.")
    material_group, match = table_group(
        matmain_group_id, _turn_groups(turn)
    )
    if strength_mpa is None and hardness_hb is None and hardness_hrc is None:
        raise TurningDataError(
            "Для поправки по материалу нужны прочность или твёрдость."
        )
    corrections: list[tuple[str, Decimal, str]] = []
    material_rows = tables.get("poprav_koef_turn_mat", ())
    if hardness_hb is not None:
        rows = _rows_from(material_rows, "tverdost_hb", hardness_hb)
    elif hardness_hrc is not None:
        rows = _rows_from(material_rows, "tverdost_hrc", hardness_hrc)
    else:
        rows = _rows_from(material_rows, "prochnost_mpa", strength_mpa)
    if rows:
        value = number(rows[0].get("koeff"))
        if value is not None:
            kod = number(rows[0].get("kod_id"))
            corrections.append(
                (
                    "материал (прочность/твёрдость)",
                    value,
                    "ADEM · rerez_tabl.mdb · poprav_koef_turn_mat · "
                    f"KOD_ID {kod}",
                )
            )
    kind_value, kind_source = _correction(
        tables, "poprav_koef_turn_vid_zag", vid_zagot=_clean(blank_kind)
    )
    if kind_value is None:
        kind_value = _bracket(blank_kind)
        kind_source = "ADEM · rerez_tabl.mdb · poprav_koef_turn_vid_zag"
    if kind_value is not None:
        corrections.append(("вид заготовки", kind_value, kind_source))
    rigidity_value, rigidity_source = _correction(
        tables, "poprav_koef_turn_spid", spid=_clean(rigidity)
    )
    if rigidity_value is None:
        rigidity_value = _bracket(rigidity)
        rigidity_source = "ADEM · rerez_tabl.mdb · poprav_koef_turn_spid"
    if rigidity_value is not None:
        corrections.append(("жёсткость системы", rigidity_value, rigidity_source))
    period_rows = _rows_from(
        tables.get("poprav_koef_turn_period_instr", ()), "t", tool_life_min
    )
    if period_rows:
        value = number(period_rows[0].get("koeff"))
        if value is not None:
            kod = number(period_rows[0].get("kod_id"))
            corrections.append(
                (
                    "период стойкости",
                    value,
                    "ADEM · rerez_tabl.mdb · poprav_koef_turn_period_instr "
                    f"· KOD_ID {kod}",
                )
            )
    material_name = _clean(tool_material)
    value, source = _correction(
        tables, "poprav_koef_turn_mat_instr", mat_instr=material_name
    )
    if value is None and len(material_name) > 2:
        value, source = _correction(
            tables, "poprav_koef_turn_mat_instr", mat_instr=material_name[:2]
        )
    if value is None and len(material_name) > 1:
        value, source = _correction(
            tables, "poprav_koef_turn_mat_instr", mat_instr=material_name[:1]
        )
    if value is not None:
        corrections.append(("материал инструмента", value, source))
    angle_rows = _rows_from(
        tables.get("poprav_koef_turn_ug_fi_instr", ()), "ugol_fi", main_angle_deg
    )
    if angle_rows:
        value = number(angle_rows[0].get("koeff"))
        if value is not None:
            kod = number(angle_rows[0].get("kod_id"))
            corrections.append(
                (
                    "главный угол в плане",
                    value,
                    "ADEM · rerez_tabl.mdb · poprav_koef_turn_ug_fi_instr "
                    f"· KOD_ID {kod}",
                )
            )
    if machinability is not None:
        corrections.append(
            (
                "коэффициент обрабатываемости MATKOEFOBR",
                machinability,
                "ADEM · ADEMGMD_COMMON.MDB · MATMAIN",
            )
        )
    koeff = _ONE
    for _, value, _ in corrections:
        koeff *= value
    candidates = [
        row
        for row in turn
        if number(row.get("gruppa_obr_mater")) == Decimal(material_group)
        and number(row.get("gr_name_perehod")) == Decimal(group_id)
        and (d := number(row.get("D"))) is not None
        and d >= diameter_mm
    ]
    if not candidates:
        raise TurningDataError(
            "Нет строк rerez_turn для группы материала, перехода и диаметра."
        )
    # Наименьший D не меньше обрабатываемого: D == min(D ≥ d) внутри группы.
    row_d = [_decimal(row.get("D")) for row in candidates]
    lower = min(row_d)
    rows = [
        row
        for row in candidates
        if _decimal(row.get("D")) == lower
    ]
    rows.sort(key=lambda row: (_decimal(row.get("V")), _decimal(row.get("So"))))
    row = rows[0]
    table_v = _decimal(row.get("V"))
    table_so = _decimal(row.get("So"))
    v = _half_up(table_v * koeff)
    n = _half_up(v * Decimal("1000") / (PI * diameter_mm))
    accepted_so = accepted_n = accepted_v = None
    notes: list[str] = []
    if feed_series:
        accepted_so = _corrected(table_so, feed_series)
        if accepted_so != table_so:
            notes.append(
                f"Подача {table_so} приведена к паспорту станка: {accepted_so}."
            )
    if rpm_series:
        accepted_n = _corrected(n, rpm_series)
        if accepted_n != n:
            notes.append(
                f"Обороты {n} приведены к паспорту станка: {accepted_n}."
            )
        accepted_v = _half_up(PI * diameter_mm * accepted_n / Decimal("1000"))
    if match == "mapped":
        notes.append(
            "Группа режимов выбрана по утверждаемому соответствию "
            f"групп материала {matmain_group_id} → {material_group}."
        )
    return TabularResult(
        group_id=group_id,
        group_title=group_title,
        row_kod_id=int(number(row.get("kod_id")) or 0),
        row_d_mm=lower,
        recommended_so_mm=table_so,
        recommended_v_m_min=v,
        recommended_n_rpm=n,
        corrections=tuple(corrections),
        koeff=koeff,
        accepted_so_mm=accepted_so,
        accepted_n_rpm=accepted_n,
        accepted_v_m_min=accepted_v,
        notes=tuple(notes),
    )


def _turn_groups(turn: Rows) -> list[int]:
    return sorted(
        {
            int(group)
            for row in turn
            if (group := number(row.get("gruppa_obr_mater"))) is not None
        }
    )


# ---- стандартный расчёт (00000200 → 202 → 203 → Raschet_P/N → To) ----------


@dataclass(frozen=True)
class StandardResult:
    depth_mm: Decimal
    feed_table_mm: Decimal
    feed_correction: Decimal
    feed_accepted_mm: Decimal
    speed_formula: str
    cv: Decimal
    xv: Decimal
    yv: Decimal
    mv: Decimal
    kmv: Decimal
    kpv: Decimal
    kiv: Decimal
    kfiv: Decimal
    v_calculated_m_min: Decimal
    n_requested_rpm: Decimal
    n_accepted_rpm: Decimal
    v_accepted_m_min: Decimal
    power_force_kgf: Decimal
    power_required_kw: Decimal
    power_spindle_kw: Decimal | None
    power_ok: bool
    power_note: str
    approach_mm: Decimal
    overrun_mm: Decimal
    path_length_mm: Decimal
    to_min: Decimal
    sources: dict[str, str] = field(default_factory=dict)


STANDARD_OPERATION = "черновое наружное точение"
CAST_IRON_TURNING = {
    "чугун серый": ("rerezV16.txt", "rerezP16.txt", Decimal(190)),
    "чугун ковкий": ("rerezV17.txt", "rerezP17.txt", Decimal(150)),
}


def standard_turning_mode(
    *,
    diameter_mm: Decimal,
    end_diameter_mm: Decimal,
    length_mm: Decimal,
    passes: int,
    material_group: str,
    strength_mpa: Decimal | None,
    tool_type: str,
    tool_material: str,
    tool_life_min: Decimal,
    main_angle_deg: Decimal,
    overrun_mm: Decimal,
    work_type: str,
    blank_kind: str,
    clamping: str,
    s_lines: Sequence[str],
    v_lines: Sequence[str],
    kiv_lines: Sequence[str],
    kfiv_lines: Sequence[str],
    p_lines: Sequence[str],
    kfip_lines: Sequence[str],
    clamping_lines: Sequence[str],
    feed_series: PassportSeries | None,
    rpm_series: PassportSeries | None,
    power_kw: Decimal | None,
    efficiency: Decimal | None,
    hardness_hb: Decimal | None = None,
) -> StandardResult:
    """Стандартный расчёт чернового наружного точения сталей и чугунов.

    Глубина резания — ``t = |D − d| / 2 / i`` (Raschet_rr_t.alg); для
    контрольного случая один проход, где семантика ADEM однозначна.
    """
    cast_iron = CAST_IRON_TURNING.get(material_group.strip().casefold())
    if cast_iron is not None:
        if hardness_hb is None or hardness_hb <= 0:
            raise TurningDataError("Для расчёта точения чугуна нужна твёрдость HB.")
        speed_table, power_table, reference_hb = cast_iron
        is_hss = _clean(tool_type).casefold() == "быстрорез"
        kmv = (reference_hb / hardness_hb) ** Decimal("1.7" if is_hss else "1.25")
        # Raschet_P.alg использует свой показатель степени для силы.
        kmp = (hardness_hb / reference_hb) ** Decimal("0.55" if is_hss else "0.4")
        feed_table, v_last, p_last = "rerezS2.txt", 10, 8
    elif material_group.casefold().startswith("сталь"):
        if strength_mpa is None or strength_mpa <= 0:
            raise TurningDataError("Для точения стали нужен предел прочности в МПа.")
        kmv = Decimal("750") / strength_mpa
        kmp = (strength_mpa / Decimal("750")) ** Decimal("0.75")
        feed_table = "rerezS1.txt"
        speed_table, power_table = "rerezV1.txt", "rerezP1.txt"
        v_last, p_last = 13, 9
    else:
        raise TurningDataError(
            f"В стандартной ветви нет коэффициентов для группы «{material_group}»."
        )
    if passes < 1:
        raise TurningDataError("Число проходов должно быть не меньше единицы.")
    if end_diameter_mm >= diameter_mm:
        raise TurningDataError(
            "Конечный диаметр должен быть меньше начального."
        )
    depth = (diameter_mm - end_diameter_mm) / Decimal("2") / Decimal(passes)
    # Строки 7–15, столбец по глубине резания.
    table_feed = _number_cell(
        choice_digit_from_table(
            s_lines,
            row_value=diameter_mm,
            column_value=depth,
            first_row=7,
            last_row=15,
        )
    )
    work = _bracket(work_type) or _ONE
    blank = _bracket(blank_kind) or _ONE
    clamp = _clamping_coefficient(
        clamping_lines, clamping, length_mm, diameter_mm
    )
    feed = table_feed * work * blank * clamp
    accepted_feed = _corrected(feed, feed_series) if feed_series else feed
    # Скорость зависит от типа режущей части и принятой подачи.
    cv, xv, yv, mv = _speed_coefficients(
        v_lines, tool_type, accepted_feed, speed_table, v_last
    )
    kpv = blank
    kiv = _plate_coefficient(kiv_lines, material_group, tool_material)
    kfiv = _number_cell(
        choice_digit_from_table(
            kfiv_lines,
            row_value=main_angle_deg,
            column_value=_ONE,
            first_row=7,
            last_row=12,
        )
    )
    # V = Cv·Kmv·Kpv·Kiv·Kfiv / (T^Mv · t^Xv · S^Yv) — Raschet_V_2.alg.
    speed = (
        cv
        * kmv
        * kpv
        * kiv
        * kfiv
        / (tool_life_min**mv * depth**xv * accepted_feed**yv)
    )
    n_requested = speed * Decimal("1000") / (PI * diameter_mm)
    n_accepted = (
        _corrected(n_requested, rpm_series) if rpm_series else n_requested
    )
    v_accepted = PI * diameter_mm * n_accepted / Decimal("1000")
    cp, xp, yp, np_ = _power_coefficients(p_lines, tool_type, power_table, p_last)
    kfip = _number_cell(
        choice_digit_from_table(
            kfip_lines,
            row_value=main_angle_deg,
            column_value=_ONE,
            first_row=7,
            last_row=10,
        )
    )
    force = cp * depth**xp * accepted_feed**yp * v_accepted**np_ * kmp * kfip
    power = force * v_accepted / Decimal("6120")
    spindle = (
        power_kw * efficiency
        if power_kw is not None and efficiency is not None
        else None
    )
    if spindle is None:
        power_ok, note = True, "Мощность станка не задана — проверка пропущена."
    elif power <= spindle:
        power_ok, note = True, "Мощность привода достаточна."
    else:
        # Перегрузка до 25% допускается при To до минуты (Raschet_N.alg).
        to_probe = _basic_time(
            length_mm, depth, passes, main_angle_deg, overrun_mm,
            accepted_feed, n_accepted,
        )
        if to_probe <= _ONE and power <= spindle * Decimal("1.25"):
            power_ok, note = True, (
                "Допустима кратковременная перегрузка до 25% "
                "(основное время до 1 минуты)."
            )
        else:
            factor = power / spindle
            n_accepted = (
                _corrected(n_accepted / factor, rpm_series)
                if rpm_series
                else n_accepted / factor
            )
            v_accepted = PI * diameter_mm * n_accepted / Decimal("1000")
            power = force * v_accepted / Decimal("6120")
            power_ok, note = False, (
                "Обороты снижены из-за недостаточной мощности привода."
            )
    approach, path_length, to = _approach_time(
        length_mm, depth, passes, main_angle_deg, overrun_mm,
        accepted_feed, n_accepted,
    )
    return StandardResult(
        depth_mm=depth,
        feed_table_mm=table_feed,
        feed_correction=work * blank * clamp,
        feed_accepted_mm=accepted_feed,
        speed_formula="V = Cv·Kmv·Kpv·Kiv·Kfiv / (T^Mv · t^Xv · S^Yv)",
        cv=cv,
        xv=xv,
        yv=yv,
        mv=mv,
        kmv=kmv,
        kpv=kpv,
        kiv=kiv,
        kfiv=kfiv,
        v_calculated_m_min=speed,
        n_requested_rpm=n_requested,
        n_accepted_rpm=n_accepted,
        v_accepted_m_min=v_accepted,
        power_force_kgf=force,
        power_required_kw=power,
        power_spindle_kw=spindle,
        power_ok=power_ok,
        power_note=note,
        approach_mm=approach,
        overrun_mm=overrun_mm,
        path_length_mm=path_length,
        to_min=to,
        sources={
            "feed_table_mm": f"ADEM · GMD/ALG/REREZ/txt/{feed_table}",
            "cv": f"ADEM · GMD/ALG/REREZ/txt/{speed_table}",
            "kiv": "ADEM · GMD/ALG/REREZ/txt/rerezV7.txt",
            "kfiv": "ADEM · GMD/ALG/REREZ/txt/rerezV8.txt",
            "power_force_kgf": (
                f"ADEM · GMD/ALG/REREZ/txt/{power_table} · rerezP8.txt"
            ),
            "to_min": "ADEM · Raschet_rr_to.alg",
        },
    )


def _clamping_coefficient(
    clamping_lines: Sequence[str],
    clamping: str,
    length_mm: Decimal,
    diameter_mm: Decimal,
) -> Decimal:
    """Схема установки: rerez10 по отношению L/D и способу крепления.

    Номер столбца — пункт меню rerez9 плюс один (00000292.alg); отношение
    L/D ограничивается пятью.
    """
    schemes = (
        "в патроне",
        "в патроне с поджатием",
        "в центрах",
        "с использованием люнета",
        "в приспособлении",
    )
    index = next(
        (
            position
            for position, name in enumerate(schemes, start=1)
            if clamping.casefold().startswith(name)
        ),
        None,
    )
    if index is None:
        raise TurningDataError(f"Неизвестная схема крепления: «{clamping}».")
    ratio = length_mm / diameter_mm
    if ratio == 0:
        return _ONE
    if ratio > 5:
        ratio = Decimal("5")
    # Строки 7–9 — отношения L/D 5/10/100; столбец — номер пункта меню + 1.
    return _number_cell(
        choice_digit_from_table(
            clamping_lines,
            row_value=ratio,
            column_value=Decimal(index + 1),
            first_row=7,
            last_row=9,
        )
    )


def _speed_coefficients(
    v_lines: Sequence[str],
    tool_type: str,
    feed: Decimal,
    table: str,
    last_row: int,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Cv, Xv, Yv, Mv по ChoiceFromTable8_V.alg."""
    for line in v_lines[6:last_row]:
        cells = _row_cells(line, 7)
        if len(cells) < 7:
            continue
        blade, plate, limit = cells[0], cells[1], cells[2]
        if blade.casefold() != "нет":
            continue
        if plate.casefold() != _clean(tool_type).casefold():
            continue
        value = number(limit) or Decimal("0")
        if feed <= value:
            cv, xv, yv, mv = (number(cell) for cell in cells[3:7])
            if None in (cv, xv, yv, mv):
                break
            return cv, xv, yv, mv  # type: ignore[return-value]
    raise TurningDataError(
        f"В {table} нет строки для сочетания типа пластины и подачи."
    )


def _power_coefficients(
    p_lines: Sequence[str], tool_type: str, table: str, last_row: int
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Cp, Xp, Yp, Np по ChoiceFromTable_P.alg."""
    for line in p_lines[6:last_row]:
        cells = _row_cells(line, 7)
        if len(cells) < 7:
            continue
        blade, plate = cells[0], cells[1]
        if blade.casefold() != "нет":
            continue
        if plate.casefold() != _clean(tool_type).casefold():
            continue
        cp, xp, yp, np_ = (number(cell) for cell in cells[3:7])
        if None in (cp, xp, yp, np_):
            break
        return cp, xp, yp, np_  # type: ignore[return-value]
    raise TurningDataError(
        f"В {table} нет строки для типа пластины инструмента."
    )


def _plate_coefficient(
    kiv_lines: Sequence[str], material_group: str, tool_material: str
) -> Decimal:
    """Kiv по rerezV7 (ChoiceFromTable15_V.alg): группа + марка пластины."""
    for line in kiv_lines[6:]:
        position = line.find("|")
        if position < 0:
            continue
        group = line[:position].strip()
        if group.casefold() != _clean(material_group).casefold():
            continue
        rest = line[position + 1 :]
        if _first_cell(rest).casefold() != _clean(tool_material).casefold():
            continue
        tail = rest[rest.find("|") + 1 :]
        return number(_first_cell(tail)) or _ONE
    return _ONE


def _cotangent(degrees: Decimal) -> Decimal:
    """ctg(φ): при φ = 90° тангенс бесконечен — врезание равно нулю."""
    radians = math.radians(float(degrees))
    tangent = math.tan(radians)
    if tangent == 0 or abs(tangent) > 1e12:
        return Decimal("0")
    return Decimal(str(1.0 / tangent))


def _approach_time(
    length_mm: Decimal,
    depth: Decimal,
    passes: int,
    main_angle_deg: Decimal,
    overrun_mm: Decimal,
    feed: Decimal,
    n_rpm: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    """Врезание, длина пути и To по Raschet_rr_to.alg.

    Врезание ``y = t·ctg(φ)``; путь ``L = длина + y + перебег``;
    ``To = L·i / (S·n)``.
    """
    approach = depth * _cotangent(main_angle_deg)
    path = length_mm + approach + overrun_mm
    to = path / (feed * n_rpm) * Decimal(passes)
    return approach, path, to


def _basic_time(
    length_mm: Decimal,
    depth: Decimal,
    passes: int,
    main_angle_deg: Decimal,
    overrun_mm: Decimal,
    feed: Decimal,
    n_rpm: Decimal,
) -> Decimal:
    return _approach_time(
        length_mm, depth, passes, main_angle_deg, overrun_mm, feed, n_rpm
    )[2]
