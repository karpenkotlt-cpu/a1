"""Сверка справочников проекта с записями ADEM до публикации пакета.

Материалы сопоставляются по марке и стандарту, станки — по модели в названии
рабочего центра. Результат — наблюдения: совпадение, конфликт, данные только
в ADEM или только в проекте. Решение по конфликту принимается отдельно.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

FindingStatus = Literal["conflict", "match", "adem_only", "project_only"]
FindingKind = Literal["value", "mapping"]
Row = Mapping[str, Any]

COMMON_SOURCE = "GMD/BASE/CommonBase/ADEMGMD_COMMON.MDB"
REREZ_SOURCE = "GMD/BASE/ademgmd_rerez.mdb"
MACHINE_TABLES = ("OBORPTOK", "OBORPFREZ", "OBORPDRIL", "OBORPSHLIF")
DENSITY_TOLERANCE = Decimal("0.01")
POWER_TOLERANCE = Decimal("0.05")
_PRECISION = Decimal("0.000001")

_CLASS_WORDS = frozenset(
    word.upper()
    for word in (
        "Сталь",
        "Стали",
        "Сталей",
        "Сплав",
        "Сплава",
        "Сплавы",
        "Алюминиевый",
        "Алюминиевая",
        "Алюминиевые",
        "Нержавеющая",
        "Нержавеющий",
        "Конструкционная",
        "Качественная",
        "Углеродистая",
        "Инструментальная",
        "Легированная",
        "Низколегированная",
        "Жаропрочная",
        "Жаростойкая",
        "Коррозионностойкая",
        "Титановый",
        "Титановая",
        "Медный",
        "Медная",
        "Цинковый",
        "Цинковая",
        "Свинцовый",
        "Свинцовая",
        "Оловянный",
        "Магниевый",
        "Магниевая",
        "Молибденовый",
        "Вольфрамовый",
        "Дюраль",
        "Прокат",
        "Лист",
        "Круг",
        "Пруток",
        "Труба",
        "Полоса",
        "Поковка",
        "Отливка",
        "Шестигранник",
        "Квадрат",
        "Уголок",
        "Швеллер",
        "Балка",
    )
)
_LOOKALIKE = str.maketrans(
    {
        "А": "A",
        "В": "B",
        "Е": "E",
        "К": "K",
        "М": "M",
        "Н": "H",
        "О": "O",
        "Р": "P",
        "С": "C",
        "Т": "T",
        "Х": "X",
        "У": "Y",
    }
)


@dataclass(frozen=True)
class ProjectMaterial:
    id: int
    grade: str
    gost: str | None
    iso_group: str
    density_g_cm3: Decimal
    machinability_factor: Decimal


@dataclass(frozen=True)
class ProjectMachine:
    id: int
    code: str
    name: str
    max_turning_diameter_mm: Decimal | None
    spindle_power_kw: Decimal | None
    max_rpm: int | None


@dataclass(frozen=True)
class Finding:
    code: str
    entity: str
    field: str
    status: FindingStatus
    kind: FindingKind
    project_id: int
    project_name: str
    project_value: str | None
    project_unit: str | None
    adem_value: str | None
    adem_unit: str | None
    adem_source: str
    note: str | None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def with_tables(tables: Mapping[str, Sequence[Row]]) -> dict[str, Sequence[Row]]:
    return {name.casefold(): rows for name, rows in tables.items()}


def table_named(tables: Mapping[str, Sequence[Row]], name: str) -> list[Row]:
    return list(tables.get(name.casefold(), ()))


def number(value: Any) -> Decimal | None:
    """Число из записи ADEM. Поля типа REAL приходят с шумом одинарной
    точности (0.40000000596…), поэтому результат округляется до шести знаков."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).strip().replace(",", ".")).quantize(_PRECISION)
    except InvalidOperation:
        return None


def trim(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def text_number(value: Any) -> str | None:
    """Число из записи ADEM текстом без шумных нулей; пустое значение — None."""
    parsed = number(value)
    return trim(parsed) if parsed is not None else None


def distinct_numbers(rows: Sequence[Row], column: str) -> list[Decimal]:
    return sorted(
        {value for row in rows if (value := number(row.get(column))) is not None}
    )


def grade_cores(grade: str) -> list[str]:
    """Марки без имени класса: «Ст3 / Сталь 20 / 09Г2С» → [СТ3, 20, 09Г2С]."""
    cores: list[str] = []
    for part in re.split(r"[/;,]", grade):
        words = [word for word in re.split(r"[\s\-–]+", part.strip()) if word]
        while words and words[0].upper().replace("Ё", "Е") in _CLASS_WORDS:
            words.pop(0)
        if words:
            cores.append(" ".join(words).upper().replace("Ё", "Е"))
    return cores


def _marka(text: Any) -> str:
    return (
        re.sub(r"\s+", "", str(text or "")).upper().replace("Ё", "Е").replace(",", ".")
    )


def match_material_rows(
    matmain: Sequence[Row], marka: Mapping[Any, Any], grade: str
) -> list[Row]:
    matched: dict[Any, Row] = {}
    for core in grade_cores(grade):
        key = _marka(core)
        rows = [row for row in matmain if _marka(marka.get(row.get("MATMARKA"))) == key]
        if not rows and len(key) <= 4:
            rows = [
                row
                for row in matmain
                if _marka(marka.get(row.get("MATMARKA"))).startswith(key)
            ]
        for row in rows:
            matched[row.get("KOD_ID")] = row
    return sorted(
        matched.values(),
        key=lambda row: (row.get("KOD_ID") is None, row.get("KOD_ID") or 0),
    )


def _standard_key(text: Any) -> str:
    return re.sub(r"[^\d\-/]", "", str(text or ""))


def _standard_number(text: Any) -> str:
    """Номер стандарта без года редакции: «ГОСТ 1050-2013» → «1050»."""
    return re.sub(r"-\d{2,4}$", "", _standard_key(text))


@dataclass(frozen=True)
class _Subject:
    prefix: str
    entity: str
    project_id: int
    project_name: str
    source: str


def _status(project: Any, adem: Sequence[Any], equal: bool) -> FindingStatus:
    if project is None:
        return "adem_only" if adem else "project_only"
    if not adem:
        return "project_only"
    return "match" if equal else "conflict"


def _finding(
    subject: _Subject,
    field: str,
    status: FindingStatus,
    *,
    kind: FindingKind,
    project_value: str | None,
    project_unit: str | None,
    adem_value: str | None,
    adem_unit: str | None,
    note: str | None,
) -> Finding:
    return Finding(
        code=f"{subject.prefix}:{field}",
        entity=subject.entity,
        field=field,
        status=status,
        kind=kind,
        project_id=subject.project_id,
        project_name=subject.project_name,
        project_value=project_value,
        project_unit=project_unit,
        adem_value=adem_value,
        adem_unit=adem_unit,
        adem_source=subject.source,
        note=note,
    )


def _numeric(
    subject: _Subject,
    field: str,
    unit: str,
    project: Decimal | None,
    adem: Sequence[Decimal],
    tolerance: Decimal,
    *,
    note: str | None = None,
    kind: FindingKind = "value",
) -> Finding:
    status = _status(
        project,
        adem,
        project is not None
        and bool(adem)
        and all(abs(project - value) <= tolerance for value in adem),
    )
    return _finding(
        subject,
        field,
        status,
        kind=kind,
        project_value=trim(project) if project is not None else None,
        project_unit=unit if project is not None else None,
        adem_value="; ".join(trim(value) for value in sorted(set(adem))) or None,
        adem_unit=unit if adem else None,
        note=note,
    )


def _text(
    subject: _Subject,
    field: str,
    unit: str,
    project: str | None,
    adem: Sequence[str],
    *,
    equal: bool = False,
    note: str | None = None,
    kind: FindingKind = "value",
) -> Finding:
    return _finding(
        subject,
        field,
        _status(project, adem, equal),
        kind=kind,
        project_value=project,
        project_unit=None if project is None else "",
        adem_value="; ".join(sorted(set(adem))) or None,
        adem_unit=unit if adem else None,
        note=note,
    )


def compare_materials(
    materials: Iterable[ProjectMaterial], common: Mapping[str, Sequence[Row]]
) -> list[Finding]:
    tables = with_tables(common)
    matmain = table_named(tables, "MATMAIN")
    marka = {
        row.get("KOD_ID"): row.get("MATMARKA")
        for row in table_named(tables, "MATMARKA")
    }
    gost = {
        row.get("KOD_ID"): row.get("STANDARD") for row in table_named(tables, "GOST")
    }
    groups = {row.get("KOD_ID"): row for row in table_named(tables, "NAMEGROUPMAT")}
    group_iso = {row.get("KOD_ID"): row for row in table_named(tables, "GROUPISO")}
    base_iso = {
        row.get("KOD_ID"): row.get("SIGN")
        for row in table_named(tables, "BASEGROUPISO")
    }
    findings: list[Finding] = []
    for material in materials:
        rows = match_material_rows(matmain, marka, material.grade)
        subject = _Subject(
            prefix=f"material:{material.id}",
            entity="material",
            project_id=material.id,
            project_name=material.grade,
            source=f"{COMMON_SOURCE} · MATMAIN",
        )
        if not rows:
            findings.append(
                _text(
                    subject,
                    "grade",
                    "",
                    material.grade,
                    [],
                    note="Марка проекта не найдена в MATMAIN.",
                )
            )
            continue
        ids = ", ".join(str(row.get("KOD_ID")) for row in rows)
        subject = _Subject(
            prefix=subject.prefix,
            entity=subject.entity,
            project_id=subject.project_id,
            project_name=subject.project_name,
            source=f"{COMMON_SOURCE} · MATMAIN · KOD_ID {ids}",
        )
        densities = distinct_numbers(rows, "RO")
        findings.append(
            _numeric(
                subject,
                "density_g_cm3",
                "г/см³",
                material.density_g_cm3,
                densities,
                DENSITY_TOLERANCE,
                note=(
                    "ADEM хранит одну плотность на группу марок."
                    if len(densities) == 1 and len(rows) > 1
                    else None
                ),
            )
        )
        standards = sorted(
            {str(gost[row["STANDARD"]]) for row in rows if row.get("STANDARD") in gost}
        )
        project_number = _standard_number(material.gost or "")
        editions = [
            text for text in standards if _standard_number(text) == project_number
        ]
        if not standards or not material.gost:
            note = None
        elif not editions:
            note = "Стандарт проекта в ADEM не найден."
        elif material.gost not in editions:
            note = "Редакция стандарта отличается: " + "; ".join(editions) + "."
        else:
            note = None
        findings.append(
            _text(
                subject,
                "gost",
                "",
                material.gost,
                standards,
                equal=material.gost in editions,
                note=note,
            )
        )
        signs: set[str] = set()
        for row in rows:
            group = groups.get(row.get("GRUPPA_MAT"))
            iso = group_iso.get(group.get("GROUPISO")) if group else None
            sign = base_iso.get(iso.get("BASEGROUP")) if iso else None
            if sign:
                signs.add(str(sign))
        findings.append(
            _text(
                subject,
                "iso_group",
                "",
                material.iso_group,
                sorted(signs),
                note=(
                    None
                    if signs
                    else "В ADEM привязка группы ISO для этой марки не заполнена."
                ),
            )
        )
        findings.append(
            _numeric(
                subject,
                "machinability_factor",
                "коэф.",
                material.machinability_factor,
                distinct_numbers(rows, "MATKOEFOBR"),
                DENSITY_TOLERANCE,
                note=(
                    "Соответствие MATKOEFOBR → machinability_factor "
                    "требует утверждения."
                ),
                kind="mapping",
            )
        )
        for column, unit_column, default_unit in (
            ("PROCHNOST", "EDPROCHNOST", "МПа"),
            ("TVERDOST", "EDTVERDOST", "HB"),
        ):
            values = [value for value in distinct_numbers(rows, column) if value > 0]
            units = sorted(
                {str(row.get(unit_column)) for row in rows if row.get(unit_column)}
            )
            if values:
                findings.append(
                    _text(
                        subject,
                        column,
                        units[0] if units else default_unit,
                        None,
                        [trim(value) for value in values],
                        note="Данные есть только в ADEM.",
                    )
                )
    return findings


def model_key(text: Any) -> str:
    """Модель без регистра, разделителей и разницы латиница/кириллица."""
    return re.sub(r"[\s\-/]", "", str(text or "")).upper().translate(_LOOKALIKE)


def _rpm_upper(row: Row) -> Decimal | None:
    for column, lower in (("NSHPINDEL", "UPSHP"), ("NSHP_GOR", "UPSHPG")):
        found = [
            value
            for value in (
                number(part) for part in str(row.get(column) or "").split(";")
            )
            if value is not None
        ]
        if found:
            return max(found)
        upper = number(row.get(lower))
        if upper is not None:
            return upper
    return None


def compare_machines(
    machines: Iterable[ProjectMachine], rerez: Mapping[str, Sequence[Row]]
) -> list[Finding]:
    tables = with_tables(rerez)
    passports = [(name, table_named(tables, name)) for name in MACHINE_TABLES]
    findings: list[Finding] = []
    for machine in machines:
        key = model_key(machine.name.rsplit(" ", 1)[-1])
        rows = [
            (name, row)
            for name, table in passports
            for row in table
            if key and model_key(row.get("MODEL_TIP")) == key
        ]
        subject = _Subject(
            prefix=f"machine:{machine.id}",
            entity="machine",
            project_id=machine.id,
            project_name=machine.name,
            source=f"{REREZ_SOURCE} · {', '.join(MACHINE_TABLES)}",
        )
        if not rows:
            findings.append(
                _text(
                    subject,
                    "model",
                    "",
                    machine.code,
                    [],
                    note="Модель из названия центра не найдена в паспортах ADEM.",
                )
            )
            continue
        subject = _Subject(
            prefix=subject.prefix,
            entity=subject.entity,
            project_id=subject.project_id,
            project_name=subject.project_name,
            source=f"{REREZ_SOURCE} · "
            + ", ".join(
                sorted({f"{name} KOD_ID {row.get('KOD_ID')}" for name, row in rows})
            ),
        )
        findings.append(
            _numeric(
                subject,
                "spindle_power_kw",
                "кВт",
                machine.spindle_power_kw,
                distinct_numbers([row for _, row in rows], "ND_MOSHNOS"),
                POWER_TOLERANCE,
            )
        )
        turning = [row for name, row in rows if name == "OBORPTOK"]
        over_bed = distinct_numbers(turning, "D_MAX_STAN")
        over_support = distinct_numbers(turning, "D_MAX_SUP")
        if over_bed or machine.max_turning_diameter_mm is not None:
            findings.append(
                _numeric(
                    subject,
                    "max_turning_diameter_mm",
                    "мм",
                    machine.max_turning_diameter_mm,
                    over_bed,
                    DENSITY_TOLERANCE,
                    note=(
                        "В ADEM диаметр над станиной хранится отдельно "
                        "от диаметра над суппортом."
                    ),
                )
            )
        if over_support:
            findings.append(
                _text(
                    subject,
                    "D_MAX_SUP",
                    "мм",
                    None,
                    [trim(value) for value in over_support],
                    note="Диаметр над суппортом: в проекте поля нет.",
                )
            )
        upper = sorted(
            {value for _, row in rows if (value := _rpm_upper(row)) is not None}
        )
        findings.append(
            _numeric(
                subject,
                "max_rpm",
                "об/мин",
                Decimal(machine.max_rpm) if machine.max_rpm else None,
                upper,
                DENSITY_TOLERANCE,
                note=(
                    "Для ступенчатого ряда взят верхний предел; "
                    "бесступенчатый — по UPSHP."
                    if upper
                    else "Ряд оборотов в паспорте ADEM не разобран."
                ),
            )
        )
    return findings


def finding_stats(findings: Iterable[Finding | Mapping[str, Any]]) -> dict[str, int]:
    stats = {"match": 0, "conflict": 0, "adem_only": 0, "project_only": 0}
    for finding in findings:
        status = finding["status"] if isinstance(finding, Mapping) else finding.status
        stats[status] += 1
    return stats
