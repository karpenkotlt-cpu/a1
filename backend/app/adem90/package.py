"""Доступ к версиям пакета ADEM и проверка его целостности.

Проверка сверяет выгрузки ``normalized`` с манифестом по размеру и сумме
SHA-256, обязательные файлы — с их наличием, а расчётные группы — с индексом
исходников. Чистая установка считает по выгрузкам и индексу. Если исходное
дерево скопировано локально, проверяется его полнота.
"""

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from importlib.resources import files
from pathlib import Path

from app.adem90.common import sha256_file
from app.adem90.manifest import (
    MANIFEST_NAME,
    NORMALIZED_DIR,
    SOURCE_DIR,
    Manifest,
)
from app.adem90.source import read_index

DATA_PACKAGE = "app.adem90"


@dataclass
class PackageCheck:
    version: str
    content_sha256: str
    problems: list[str] = field(default_factory=list)
    broken_groups: dict[str, list[str]] = field(default_factory=dict)
    normalized_checked: int = 0
    source_checked: int = 0
    source_available: bool = False

    @property
    def ok(self) -> bool:
        return not self.problems


def data_dir() -> Path:
    return Path(str(files(DATA_PACKAGE).joinpath("data")))


def package_dir(version: str) -> Path:
    return data_dir() / version


def available_versions() -> list[str]:
    """Версии с готовым манифестом, по возрастанию имени."""
    root = data_dir()
    if not root.is_dir():
        return []
    return sorted(path.parent.name for path in root.glob(f"*/{MANIFEST_NAME}"))


def version_directories() -> list[str]:
    """Все каталоги версий, включая ещё не собранные (без манифеста)."""
    root = data_dir()
    if not root.is_dir():
        return []
    return sorted(path.name for path in root.iterdir() if path.is_dir())


def load_manifest(directory: Path) -> Manifest:
    return Manifest.model_validate_json(
        (directory / MANIFEST_NAME).read_text(encoding="utf-8")
    )


def _check_file(
    path: Path, size: int, digest: str, problems: list[str], label: str
) -> bool:
    if not path.is_file():
        problems.append(f"Отсутствует файл {label}")
        return False
    if path.stat().st_size != size:
        problems.append(f"Изменён размер файла {label}")
        return False
    if sha256_file(path) != digest:
        problems.append(f"Не совпадает сумма SHA-256 файла {label}")
        return False
    return True


def _entry_present(entry: str, paths: set[str], directories: set[str]) -> bool:
    key = entry.casefold().rstrip("/")
    if "*" in key:
        return any(fnmatchcase(path, key) for path in paths)
    return key in paths or key in directories


def verify_package(directory: Path, *, deep_source: bool = False) -> PackageCheck:
    manifest_path = directory / MANIFEST_NAME
    if not manifest_path.is_file():
        return PackageCheck(
            version=directory.name,
            content_sha256="",
            problems=[f"Отсутствует файл {MANIFEST_NAME}"],
        )
    manifest = load_manifest(directory)
    check = PackageCheck(
        version=manifest.version, content_sha256=manifest.content_sha256
    )
    present: set[str] = set()
    for entry in manifest.normalized:
        if _check_file(
            directory / NORMALIZED_DIR / entry.file,
            entry.size,
            entry.sha256,
            check.problems,
            f"{NORMALIZED_DIR}/{entry.file}",
        ):
            present.add(entry.file)
            check.normalized_checked += 1
    for name in manifest.required_normalized:
        if name not in present:
            check.problems.append(
                f"Обязательный файл недоступен: {NORMALIZED_DIR}/{name}"
            )

    index_path = directory / manifest.source.index
    if index_path.is_file():
        if sha256_file(index_path) != manifest.source.sha256:
            check.problems.append(
                f"Не совпадает сумма SHA-256 файла {manifest.source.index}"
            )
            return check
        items = read_index(index_path)
        roots = {item.path.split("/", 1)[0] for item in items}
        check.source_available = any(
            (directory / SOURCE_DIR / root).exists() for root in roots
        )
        paths: set[str] = set()
        directories: set[str] = set()
        for item in items:
            paths.add(item.path.casefold())
            parts = item.path.casefold().split("/")
            directories.update(
                "/".join(parts[:index]) for index in range(1, len(parts))
            )
            if not check.source_available:
                continue
            if deep_source:
                checked = _check_file(
                    directory / SOURCE_DIR / item.path,
                    item.size,
                    item.sha256,
                    check.problems,
                    f"{SOURCE_DIR}/{item.path}",
                )
            else:
                path = directory / SOURCE_DIR / item.path
                checked = path.is_file() and path.stat().st_size == item.size
                if not checked:
                    check.problems.append(
                        f"Отсутствует исходник {SOURCE_DIR}/{item.path}"
                    )
            check.source_checked += int(checked)
        for group in manifest.groups:
            missing = [
                entry
                for entry in group.entries
                if not _entry_present(entry, paths, directories)
            ]
            if missing:
                check.broken_groups[group.code] = missing
    elif manifest.source.files:
        check.problems.append(f"Отсутствует индекс {manifest.source.index}")
    if deep_source and manifest.source.files and not check.source_available:
        check.problems.append(
            "Для глубокой проверки нужен локальный каталог исходников ADEM."
        )
    return check
