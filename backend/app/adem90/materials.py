"""Карточка материала, сортамент проката и инструмент из строк ADEM.

Значения берутся из рабочей базы: материалы — ``ADEMGMD_COMMON`` (MATMAIN и
справочники марок, стандартов и групп), инструмент — ``ADEMGMD`` (типы
``INSTRREZH`` и размерные ряды ``SVERLO`` / ``FREZA`` / ``REZEC``).
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.adem90.compare import number, text_number, trim
from app.adem90.passports import Value, value_fields

Row = Mapping[str, Any]

MAIN_SOURCE = "GMD/BASE/ADEMGMD.MDB"
ROUND_TABLE = "SORTAMENT_KRUG"
# Размерные ряды инструмента по виду; ключ — вид инструмента проекта.
TOOL_TABLES: dict[str, str] = {
    "drill": "SVERLO",
    "mill": "FREZA",
    "turning": "REZEC",
}
TOOL_SIZES: dict[str, tuple[str, ...]] = {
    "drill": ("D", "L", "Z", "KM"),
    "mill": ("D", "D1", "L", "Z", "R", "KM"),
    "turning": ("H", "B", "L", "R", "D"),
}
TOOL_TITLES: dict[str, str] = {"drill": "Сверло", "mill": "Фреза", "turning": "Резец"}


@dataclass(frozen=True)
class AdemMaterial:
    row_keys: tuple[int, ...]
    marka: str
    name: str | None
    standards: tuple[str, ...]
    density: Value | None
    hardness: Value | None
    strength: Value | None
    group: str | None
    subgroup: str | None
    kmv: Decimal | None
    # MATKOEFOBR — коэффициент обрабатываемости в исходной семантике ADEM.
    machinability: Decimal | None
    iso_group: str | None


def lookup(
    tables: Mapping[str, Sequence[Row]], table: str, column: str
) -> dict[Any, str]:
    return {
        row.get("KOD_ID"): str(row.get(column) or "").strip()
        for row in tables.get(table.casefold(), ())
    }


def _measured(
    rows: Sequence[Row], column: str, unit_column: str | None, unit: str
) -> Value | None:
    for row in rows:
        value = number(row.get(column))
        if value is not None and value > 0:
            found = str(row.get(unit_column) or "").strip() if unit_column else ""
            return Value(value, found or unit, column)
    return None


def build_material(
    rows: Sequence[Row], common: Mapping[str, Sequence[Row]]
) -> AdemMaterial:
    """Карточка по связанным строкам MATMAIN (составная марка — несколько строк)."""
    if not rows:
        raise ValueError("Материал ADEM без строк MATMAIN.")
    marka = lookup(common, "MATMARKA", "MATMARKA")
    name = lookup(common, "NAMEMATERIAL", "NAMEMATERIAL")
    gost = lookup(common, "GOST", "STANDARD")
    groups = {row.get("KOD_ID"): row for row in common.get("namegroupmat", ())}
    group_iso = {row.get("KOD_ID"): row for row in common.get("groupiso", ())}
    base_iso = lookup(common, "BASEGROUPISO", "SIGN")
    markas = sorted(
        {marka.get(row.get("MATMARKA"), "") for row in rows} - {""}, key=str.casefold
    )
    names = sorted({name.get(row.get("NAMEMATERIAL"), "") for row in rows} - {""})
    standards = sorted(
        {gost[row["STANDARD"]] for row in rows if row.get("STANDARD") in gost}
    )
    group_names: set[str] = set()
    signs: set[str] = set()
    for row in rows:
        group = groups.get(row.get("GRUPPA_MAT"))
        if group:
            group_names.add(str(group.get("NAMEGROUPMAT") or "").strip())
            iso = group_iso.get(group.get("GROUPISO"))
            sign = base_iso.get(iso.get("BASEGROUP")) if iso else None
            if sign:
                signs.add(sign)
    subgroups = {
        str(row.get("PODGRUPPA") or "").strip()
        for row in rows
        if str(row.get("PODGRUPPA") or "").strip()
    }
    kmv = next(
        (value for row in rows if (value := number(row.get("KMV"))) is not None), None
    )
    machinability = next(
        (value for row in rows if (value := number(row.get("MATKOEFOBR"))) is not None),
        None,
    )
    return AdemMaterial(
        row_keys=tuple(
            sorted(int(row["KOD_ID"]) for row in rows if row.get("KOD_ID") is not None)
        ),
        marka=" / ".join(markas),
        name=" / ".join(names) or None,
        standards=tuple(standards),
        density=_measured(rows, "RO", None, "г/см³"),
        hardness=_measured(rows, "TVERDOST", "EDTVERDOST", "HB"),
        strength=_measured(rows, "PROCHNOST", "EDPROCHNOST", "МПа"),
        group=", ".join(sorted(group_names)) or None,
        subgroup=", ".join(sorted(subgroups)) or None,
        kmv=kmv,
        machinability=machinability,
        iso_group=next(iter(sorted(signs)), None),
    )


def material_fields(material: AdemMaterial) -> dict[str, Any]:
    machinability = (
        {"value": trim(material.machinability), "column": "MATKOEFOBR"}
        if material.machinability is not None
        else None
    )
    return {
        "marka": material.marka,
        "name": material.name,
        "standards": list(material.standards),
        "density_g_cm3": value_fields(material.density),
        "hardness": value_fields(material.hardness),
        "strength": value_fields(material.strength),
        "group": material.group,
        "subgroup": material.subgroup,
        "kmv": trim(material.kmv) if material.kmv is not None else None,
        "machinability_coefficient": machinability,
        "iso_group": material.iso_group,
        "row_keys": list(material.row_keys),
    }


def round_assortment(common: Mapping[str, Sequence[Row]]) -> list[dict[str, Any]]:
    """Различные диаметры круга с массой погонного метра и стандартом."""
    gost = lookup(common, "GOST", "STANDARD")
    names = {row.get("KOD_ID"): row for row in common.get("sortamentname", ())}
    by_diameter: dict[Decimal, dict[str, Any]] = {}
    for row in common.get(ROUND_TABLE.casefold(), ()):
        diameter = number(row.get("D"))
        if diameter is None or diameter <= 0:
            continue
        item = by_diameter.setdefault(
            diameter, {"mass_per_m": None, "standards": set(), "rows": 0}
        )
        mass = number(row.get("MASSA"))
        if item["mass_per_m"] is None and mass is not None:
            item["mass_per_m"] = mass
        parent = names.get(row.get("PARENTID"))
        standard = gost.get(parent.get("STANDARD")) if parent else None
        if standard:
            item["standards"].add(standard)
        item["rows"] += 1
    return [
        {
            "diameter_mm": trim(diameter),
            "mass_per_m": (
                trim(item["mass_per_m"]) if item["mass_per_m"] is not None else None
            ),
            "standards": sorted(item["standards"]),
            "rows": item["rows"],
        }
        for diameter, item in sorted(by_diameter.items())
    ]


def tool_candidates(
    main: Mapping[str, Sequence[Row]],
    *,
    designation: str,
    diameter: Decimal | None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Кандидаты привязки позиции реестра к размерному ряду ADEM.

    Сильный признак — номер ГОСТ-обозначения инструмента в обозначении
    позиции (например, 2301-0100); слабый — совпадение диаметра.
    """
    types = {row.get("KOD"): row for row in main.get("instrrezh", ())}
    codes = re.findall(r"\d{3,4}-\d{3,4}", designation)
    result: list[dict[str, Any]] = []
    for kind, table in TOOL_TABLES.items():
        for row in main.get(table.casefold(), ()):
            code = str(row.get("OBOZ") or "")
            score = 2 if any(item in code for item in codes) else 0
            value = number(row.get("D"))
            close = (
                diameter is not None
                and value is not None
                and abs(value - diameter) <= Decimal("0.05")
            )
            if kind != "turning" and close:
                score += 1
            if score == 0 or row.get("KOD_ID") is None:
                continue
            sizes = {
                column: text_number(row[column])
                for column in TOOL_SIZES[kind]
                if number(row.get(column)) is not None
            }
            tool_type = types.get(row.get("INSTRUMENT"), {})
            result.append(
                {
                    "score": score,
                    "kind": kind,
                    "kind_title": TOOL_TITLES[kind],
                    "table": table,
                    "row_key": int(row["KOD_ID"]),
                    "designation": code,
                    "type": tool_type.get("FULLNAME"),
                    "dimensions": sizes,
                }
            )
    return sorted(
        result, key=lambda item: (-item["score"], item["table"], item["designation"])
    )[:limit]
