"""Чтение баз ADEM (MDB) для нормализации пакета данных.

Только этап подготовки пакета: исходный файл копируется в рабочий каталог, а
копия читается 64-битным драйвером Microsoft Access через pyodbc. Работающий
backend, установленный ADEM и 32-битный Jet для этого шага не требуются.
"""

import hashlib
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from app.adem90.common import sha256_file

DRIVER_NAME = "Microsoft Access Driver (*.mdb, *.accdb)"
_CONNECTION = "Driver={%s};Dbq=%s;ReadOnly=1;"
_INF = float("inf")
KEY_COLUMN = "KOD_ID"
DATABASE_SUFFIXES = (".mdb", ".accdb", ".mde")
_STALE_S = 3600.0
_REMOVE_ATTEMPTS = 5
_REMOVE_DELAY_S = 0.3


class MdbUnavailable(RuntimeError):
    """pyodbc или 64-битный драйвер Access не установлены."""


class MdbReadError(RuntimeError):
    """Файл MDB не открылся или одна из его таблиц не читается."""


@dataclass(frozen=True)
class ColumnDef:
    name: str
    type_name: str
    size: int | None
    digits: int | None
    nullable: bool | None
    position: int


@dataclass(frozen=True)
class TableDump:
    name: str
    columns: tuple[ColumnDef, ...]
    key: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]

    @property
    def row_count(self) -> int:
        return len(self.rows)


@dataclass(frozen=True)
class DatabaseDump:
    sha256: str
    size: int
    tables: tuple[TableDump, ...]

    @property
    def row_count(self) -> int:
        return sum(table.row_count for table in self.tables)


def encode(value: Any) -> Any:
    """Значение ODBC → JSON без потери смысла величины."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value:
            return {"$float": "NaN"}
        if value in (_INF, -_INF):
            return {"$float": "Infinity" if value > 0 else "-Infinity"}
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return {"$blob": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    return str(value)


def driver_available() -> bool:
    try:
        import pyodbc
    except ImportError:
        return False
    return DRIVER_NAME in pyodbc.drivers()


def _connect(copy: Path) -> Any:
    try:
        import pyodbc
    except ImportError as exc:
        raise MdbUnavailable(
            "Для подготовки пакета нужен pyodbc: pip install -e .[adem]"
        ) from exc
    if DRIVER_NAME not in pyodbc.drivers():
        raise MdbUnavailable(
            "Не найден 64-битный драйвер «Microsoft Access Driver (*.mdb, *.accdb)»."
        )
    return pyodbc.connect(_CONNECTION % (DRIVER_NAME, copy), timeout=60)


def _quote(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _same_table(name: str, candidate: Any) -> bool:
    return str(candidate[2]).casefold() == name.casefold()


def _table_names(cur: Any) -> list[str]:
    names = [str(row[2]) for row in cur.tables(tableType="TABLE").fetchall()]
    return sorted(names, key=str.casefold)


def _key_columns(columns: tuple[ColumnDef, ...]) -> tuple[str, ...]:
    """Ключ записей ADEM — колонка KOD_ID. Драйвер Access не отдаёт первичные
    ключи через ODBC, поэтому порядок строк задаётся по ней, если она есть."""
    return tuple(
        column.name
        for column in columns
        if column.name.casefold() == KEY_COLUMN.casefold()
    )


def _read_table(cur: Any, name: str) -> TableDump:
    quoted = _quote(name)
    columns = tuple(
        ColumnDef(
            name=str(row[3]),
            type_name=str(row[5]),
            size=None if row[6] is None else int(row[6]),
            digits=None if row[8] is None else int(row[8]),
            nullable=None if row[10] is None else bool(row[10]),
            position=int(row[16]),
        )
        for row in sorted(
            (
                row
                for row in cur.columns(table=name).fetchall()
                if _same_table(name, row)
            ),
            key=lambda row: int(row[16]),
        )
    )
    key = _key_columns(columns)
    sql = f"SELECT * FROM {quoted}"
    if key:
        sql += " ORDER BY " + ", ".join(_quote(column) for column in key)
    rows = tuple(
        tuple(encode(value) for value in row) for row in cur.execute(sql).fetchall()
    )
    return TableDump(name=name, columns=columns, key=key, rows=rows)


def read_database(source: Path, work_dir: Path) -> DatabaseDump:
    """Читает все пользовательские таблицы MDB через временную копию."""
    digest = sha256_file(source)
    size = source.stat().st_size
    work_dir.mkdir(parents=True, exist_ok=True)
    for stale in work_dir.glob("mdb-*"):
        # Драйвер держит копию какое-то время после закрытия: устаревший
        # каталог от прошлого запуска убираем, свежий не трогаем.
        if stale.is_dir() and time.time() - stale.stat().st_mtime > _STALE_S:
            _remove_tree(stale)
    tmp = Path(tempfile.mkdtemp(prefix="mdb-", dir=work_dir))
    shutil.copyfile(source, tmp / "source.mdb")
    connection = _connect(tmp / "source.mdb")
    try:
        cur = connection.cursor()
        tables = tuple(_read_table(cur, name) for name in _table_names(cur))
    except Exception as exc:
        raise MdbReadError(f"{source.name}: {exc}") from exc
    finally:
        connection.close()
        _remove_tree(tmp)
    return DatabaseDump(sha256=digest, size=size, tables=tables)


def _remove_tree(path: Path) -> None:
    for _ in range(_REMOVE_ATTEMPTS):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(_REMOVE_DELAY_S)
