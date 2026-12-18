"""Текстовые справочные таблицы ADEM — ``rerez*.txt`` и ряды проката.

Рабочие таблицы режимов и сортамента лежат текстами рядом с алгоритмами:
``GMD/ALG/REREZ/txt`` (подачи, скорости, силы, меню поправок) и
``GMD/INI/Service`` (ряды диаметров и длин проката). Алгоритмы читают их по
номерам строк и позициям колонок, поэтому нормализация сохраняет строки как
есть — без перестановки и без потери позиций — и убирает только номера строк,
которые дописывает редактор таблиц ADEM в конец каждой строки.
"""

import gzip
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.adem90.common import sha256_file, slug
from app.adem90.compare import number
from app.adem90.normalize import NormalizedEntry

SCHEMA = "adem90.reftable/1"
TABLE_ENCODING = "cp866"
TXT_DIR = "GMD/ALG/REREZ/txt"
SERVICE_DIR = "GMD/INI/Service"
GRINDING_DIR = "GMD/ALG/ALG_RR_SHLIF/TXT"
DRILL_FEED_TABLE = "GMD/ALG/ALG_RR_DRIL/TXT/Tabl_25A_L16_str277.txt"
COUNTERSINK_FEED_TABLE = "GMD/ALG/ALG_RR_DRIL/TXT/Tabl_26_L16_str277.txt"
REAM_FEED_TABLE = "GMD/ALG/ALG_RR_DRIL/TXT/Tabl_27_L16_str278.txt"
MILL_PLANE_FEED_TABLE = "GMD/ALG/ALG_RR_FREZ/TXT/S_Tabl_35_L16.txt"
MILL_SLOT_FEED_TABLE = "GMD/ALG/ALG_RR_FREZ/TXT/S_Tabl_161_L7.txt"
CAST_IRON_TURNING_REF_TABLES = tuple(
    f"{TXT_DIR}/{name}.txt"
    for name in ("rerezS2", "rerezV16", "rerezV17", "rerezP16", "rerezP17")
)
GRINDING_REF_TABLES = tuple(
    f"{GRINDING_DIR}/{name}.txt"
    for name in (
        "Tabl_5_12_Pripusk",
        "Tabl_5_12_Nizd",
        "Tabl_5_12_Spop_vrez",
        "Tabl_5_13_K1",
        "Tabl_5_13_K2",
        "Tabl_5_13_K3",
        "Tabl_5_13_K4",
        "Tabl_5_11_K6",
    )
)
LONGITUDINAL_GRINDING_TABLES = tuple(
    f"{GRINDING_DIR}/{name}.txt"
    for name in (
        "Tabl_5_15_Nizd",
        "Tabl_5_15_Sprodizd",
        "Tabl_5_16_Pripusk",
        "Tabl_5_16_Spop_period",
        "Tabl_5_17_K1",
        "Tabl_5_17_K3",
        "Tabl_5_17_K4",
    )
)
LONGITUDINAL_GRINDING_REQUIRED = (
    *LONGITUDINAL_GRINDING_TABLES,
    f"{GRINDING_DIR}/Tabl_5_11_K6.txt",
    f"{GRINDING_DIR}/Tabl_5_13_K2.txt",
)

# Таблицы для заготовки и режимов резания.
# Список привязан к точкам входа алгоритмов.
REF_TABLES: tuple[str, ...] = (
    f"{SERVICE_DIR}/diametr_prut.txt",
    f"{SERVICE_DIR}/dlina_prut.txt",
    f"{TXT_DIR}/rerezS1.txt",
    f"{TXT_DIR}/rerezV1.txt",
    f"{TXT_DIR}/rerezV7.txt",
    f"{TXT_DIR}/rerezV8.txt",
    f"{TXT_DIR}/rerezP1.txt",
    f"{TXT_DIR}/rerezP8.txt",
    f"{TXT_DIR}/rerez3.txt",
    f"{TXT_DIR}/rerez4.txt",
    f"{TXT_DIR}/rerez9.txt",
    f"{TXT_DIR}/rerez10.txt",
    DRILL_FEED_TABLE,
    COUNTERSINK_FEED_TABLE,
    REAM_FEED_TABLE,
    MILL_PLANE_FEED_TABLE,
    MILL_SLOT_FEED_TABLE,
    *CAST_IRON_TURNING_REF_TABLES,
    *GRINDING_REF_TABLES,
    *LONGITUDINAL_GRINDING_TABLES,
)

# Номер строки в конце, дописанный редактором ADEM: «... |Без охл  8».
_LINE_NUMBER = re.compile(r"\s+\d+\s*$")


@dataclass(frozen=True)
class RefTable:
    """Нормализованный текст таблицы: строки без номеров строк.

    Нумерация сохраняется 1:1 с исходным файлом: алгоритмы ADEM адресуют
    строки по номеру (``Buf(5)``, данные с 7-й строки), поэтому линейки-
    разделители и пустые строки не удаляются.
    """

    source: str
    lines: tuple[str, ...]

    def values(self) -> list[Decimal]:
        """Числовые значения строк (файлы-списки: diametr_prut, dlina_prut)."""
        parsed = [number(line.strip()) for line in self.lines]
        return [value for value in parsed if value is not None]


def clean_lines(text: str) -> list[str]:
    """Строки файла без номеров строк редактора ADEM, позиции сохранены."""
    return [_LINE_NUMBER.sub("", raw).rstrip() for raw in text.splitlines()]


def parse_ref_table(text: str, *, source: str) -> RefTable:
    return RefTable(source=source, lines=tuple(clean_lines(text)))


def load_ref_table(path: Path, *, source: str) -> RefTable:
    text = path.read_bytes().decode(TABLE_ENCODING, errors="replace")
    return parse_ref_table(text, source=source)


def ref_table_payload(table: RefTable) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "source": table.source,
        "lines": list(table.lines),
    }


def dump_ref_table(table: RefTable) -> bytes:
    text = json.dumps(
        ref_table_payload(table), ensure_ascii=False, separators=(",", ":")
    )
    return gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0)


def read_ref_table(path: Path) -> RefTable:
    payload: dict[str, Any] = json.loads(
        gzip.decompress(path.read_bytes()).decode("utf-8")
    )
    if payload.get("schema") != SCHEMA:
        raise ValueError(
            f"{path.name}: неизвестная схема таблицы {payload.get('schema')!r}"
        )
    return RefTable(
        source=str(payload["source"]),
        lines=tuple(str(line) for line in payload["lines"]),
    )


def write_ref_table(
    table: RefTable, source: Path, out_dir: Path
) -> NormalizedEntry:
    """Пишет нормализованную таблицу; сумма берётся из исходного txt."""
    data = dump_ref_table(table)
    digest = sha256_file(source)
    name = f"table-{slug(table.source)}-{digest[:12]}.json.gz"
    target = out_dir / name
    if not target.is_file() or target.read_bytes() != data:
        out_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return NormalizedEntry(
        file=name,
        sha256=sha256_file(target),
        size=len(data),
        rows=len(table.lines),
        tables=(),
        source_sha256=digest,
        sources=(table.source,),
    )
