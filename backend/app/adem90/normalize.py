"""Детерминированная выгрузка баз MDB пакета в сжатый JSON.

Одному файлу MDB соответствует один файл выгрузки: таблицы отсортированы по
имени, строки — по первичному ключу, архив без метки времени. Повторная
нормализация того же исходника даёт побитово тот же файл и ту же сумму.
"""

import gzip
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.adem90.common import sha256_file, sha256_text, slug
from app.adem90.mdb import DatabaseDump

SCHEMA = "adem90.normalized/1"


@dataclass(frozen=True)
class NormalizedEntry:
    file: str
    sha256: str
    size: int
    rows: int
    tables: tuple[tuple[str, int], ...]
    source_sha256: str
    sources: tuple[str, ...]


def build_payload(dump: DatabaseDump) -> dict[str, Any]:
    tables = sorted(dump.tables, key=lambda table: table.name.casefold())
    return {
        "schema": SCHEMA,
        "source_sha256": dump.sha256,
        "source_bytes": dump.size,
        "tables": [
            {
                "name": table.name,
                "key": list(table.key),
                "columns": [
                    {
                        "name": column.name,
                        "type": column.type_name,
                        "size": column.size,
                        "digits": column.digits,
                        "nullable": column.nullable,
                    }
                    for column in table.columns
                ],
                "rows": table.rows,
            }
            for table in tables
        ],
    }


def dump_bytes(dump: DatabaseDump) -> bytes:
    text = json.dumps(
        build_payload(dump),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    return gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0)


def normalized_name(source_path: str, sha256: str) -> str:
    return f"{slug(source_path)}-{sha256[:12]}.json.gz"


def payload_sha256(payload: dict[str, Any]) -> str:
    """Сумма содержимого без служебных полей — для сверки версий пакета."""
    tables = [
        {
            "name": table["name"],
            "key": table["key"],
            "columns": table["columns"],
            "rows": table["rows"],
        }
        for table in payload["tables"]
    ]
    return sha256_text(
        json.dumps(tables, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    )


def write_normalized(
    dump: DatabaseDump, source_path: str, out_dir: Path
) -> NormalizedEntry:
    data = dump_bytes(dump)
    name = normalized_name(source_path, dump.sha256)
    target = out_dir / name
    if not target.is_file() or target.read_bytes() != data:
        out_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return NormalizedEntry(
        file=name,
        sha256=sha256_file(target),
        size=len(data),
        rows=dump.row_count,
        tables=tuple((table.name, table.row_count) for table in dump.tables),
        source_sha256=dump.sha256,
        sources=(source_path,),
    )


def read_normalized(path: Path) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(
        gzip.decompress(path.read_bytes()).decode("utf-8")
    )
    if payload.get("schema") != SCHEMA:
        raise ValueError(
            f"{path.name}: неизвестная схема выгрузки {payload.get('schema')!r}"
        )
    return payload


def iter_tables(payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield from payload["tables"]
