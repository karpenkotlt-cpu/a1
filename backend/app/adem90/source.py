"""Копирование исходного дерева ADEM в версию пакета и индекс файлов.

В пакет попадает вся база данных установки: справочники, алгоритмы, формы и
образцы. Каталоги самого продукта и исполняемые файлы перечислены в манифесте
как исключённые, чтобы состав можно было проверить и при необходимости изменить.
"""

import hashlib
import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path

from app.adem90.common import sha256_file
from app.adem90.mdb import DATABASE_SUFFIXES

INCLUDED_TREES = ("GMD", "ncm", "2-d", "adm", "Dictionaries")
EXCLUDED_TREES = {
    "Vault": "Демонстрационные хранилища PDM — расчётных данных нет",
    "help": "Документация продукта",
    "font": "Шрифты продукта",
    "Step": "Ресурсы транслятора STEP",
    "plt": "Конфигурации плоттеров",
    "utl": "Утилиты продукта",
    "uninstall": "Деинсталлятор",
    "Katran": "Модуль постпроцессора",
    "dev": "Служебные файлы установщика",
}
SKIPPED_SUFFIXES = (".exe", ".dll", ".ocx", ".cpl", ".sys", ".chm", ".hlp")


@dataclass(frozen=True)
class SourceFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class CopyResult:
    files: tuple[SourceFile, ...]
    copied: int
    skipped_binaries: int

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.files)

    @property
    def databases(self) -> tuple[SourceFile, ...]:
        return tuple(
            item for item in self.files if item.path.lower().endswith(DATABASE_SUFFIXES)
        )


def _is_current(target: Path, size: int, digest: str) -> bool:
    return (
        target.is_file()
        and target.stat().st_size == size
        and sha256_file(target) == digest
    )


def copy_sources(source_root: Path, package_dir: Path) -> CopyResult:
    files: list[SourceFile] = []
    copied = 0
    skipped = 0
    for tree in INCLUDED_TREES:
        base = source_root / tree
        if not base.is_dir():
            raise FileNotFoundError(f"В источнике нет каталога {tree}")
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() in SKIPPED_SUFFIXES:
                skipped += 1
                continue
            rel = path.relative_to(source_root).as_posix()
            digest = sha256_file(path)
            size = path.stat().st_size
            target = package_dir / "source" / rel
            if not _is_current(target, size, digest):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                if sha256_file(target) != digest:
                    raise OSError(f"Копия отличается от источника: {rel}")
                copied += 1
            files.append(SourceFile(rel, size, digest))
    files.sort(key=lambda item: item.path.casefold())
    return CopyResult(tuple(files), copied, skipped)


def index_bytes(files: list[SourceFile]) -> bytes:
    return "".join(
        json.dumps(asdict(item), separators=(",", ":"), ensure_ascii=False) + "\n"
        for item in files
    ).encode("utf-8")


def write_index(files: list[SourceFile], path: Path) -> str:
    data = index_bytes(files)
    if not path.is_file() or path.read_bytes() != data:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def read_index(path: Path) -> list[SourceFile]:
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]
    return [
        SourceFile(str(row["path"]), int(row["size"]), str(row["sha256"]))
        for row in rows
    ]
