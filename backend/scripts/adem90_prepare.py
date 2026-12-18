"""Сборка и проверка версии пакета данных ADEM90 внутри проекта.

    python -m scripts.adem90_prepare build [--source-root ПУТЬ] [--version ИМЯ]
    python -m scripts.adem90_prepare verify [--deep] [--version ИМЯ]
    python -m scripts.adem90_prepare import [--version ИМЯ]

``build`` копирует всю базу данных установленного ADEM в ``source/`` версии,
нормализует каждую базу MDB в ``normalized/`` и записывает манифест. Без
``--source-root`` сборка читает уже скопированные исходники пакета, поэтому
повторная нормализация не требует установленного ADEM.
"""

import argparse
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from app.adem90.common import sha256_file, sha256_text
from app.adem90.forms import EXTRA_FORMS, FORM_FILES, FORMS_DIR, load_form, write_form
from app.adem90.groups import (
    CONTROLS,
    GROUPS,
    REQUIRED_SOURCE_PATHS,
    REQUIRED_SOURCE_PREFIXES,
)
from app.adem90.manifest import (
    MANIFEST_NAME,
    NORMALIZED_DIR,
    SOURCE_DIR,
    SOURCE_INDEX,
    Manifest,
    NormalizedFileDef,
    NormalizedTableDef,
    SourceSummary,
)
from app.adem90.mdb import DATABASE_SUFFIXES, MdbUnavailable, read_database
from app.adem90.normalize import NormalizedEntry, write_normalized
from app.adem90.package import (
    available_versions,
    data_dir,
    load_manifest,
    package_dir,
    verify_package,
    version_directories,
)
from app.adem90.ref_tables import REF_TABLES, load_ref_table, write_ref_table
from app.adem90.source import (
    EXCLUDED_TREES,
    INCLUDED_TREES,
    SKIPPED_SUFFIXES,
    SourceFile,
    copy_sources,
    read_index,
    write_index,
)
from app.core.config import settings

DEFAULT_SOURCE_ROOT = Path(r"C:\Program Files (x86)\Adem Group\Adem90")
VERSION_EXE = "AdemDocManagerTray.exe"


def windows_file_version(path: Path) -> str | None:
    if sys.platform != "win32":
        return None
    import ctypes

    size = ctypes.windll.version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not ctypes.windll.version.GetFileVersionInfoW(str(path), 0, size, data):
        return None
    length = ctypes.c_uint(0)
    pointer = ctypes.c_void_p()
    if not ctypes.windll.version.VerQueryValueW(
        data, "\\", ctypes.byref(pointer), ctypes.byref(length)
    ):
        return None
    words = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32))
    major, minor = words[2] >> 16, words[2] & 0xFFFF
    build, revision = words[3] >> 16, words[3] & 0xFFFF
    return f"{major}.{minor}.{build}.{revision}"


def _content_sha256(entries: list[NormalizedFileDef]) -> str:
    lines = "\n".join(f"{entry.file} {entry.sha256}" for entry in entries)
    return sha256_text(lines)


def _is_required(canonical: str) -> bool:
    return canonical.startswith(REQUIRED_SOURCE_PREFIXES) or canonical in (
        REQUIRED_SOURCE_PATHS
    )


def normalize_databases(
    directory: Path, files: list[SourceFile]
) -> list[NormalizedEntry]:
    """Читает каждую различную базу MDB один раз и пишет её выгрузку."""
    grouped: dict[str, list[str]] = defaultdict(list)
    for item in files:
        if item.path.lower().endswith(DATABASE_SUFFIXES):
            grouped[item.sha256].append(item.path)
    out_dir = directory / NORMALIZED_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(settings.adem_work_dir)
    entries: list[NormalizedEntry] = []
    for digest, paths in sorted(
        grouped.items(),
        key=lambda pair: sorted(pair[1], key=str.casefold)[0].casefold(),
    ):
        sources = sorted(paths, key=str.casefold)
        dump = read_database(directory / SOURCE_DIR / sources[0], work_dir)
        entry = write_normalized(dump, sources[0], out_dir)
        entries.append(
            NormalizedEntry(
                file=entry.file,
                sha256=entry.sha256,
                size=entry.size,
                rows=entry.rows,
                tables=entry.tables,
                source_sha256=digest,
                sources=tuple(sources),
            )
        )
        print(
            f"  {entry.rows:>7} строк {len(entry.tables):>3} табл. "
            f"{entry.size / 1024 / 1024:>6.2f} МБ  {sources[0]}",
            flush=True,
        )
    return entries


def build(source_root: Path | None, version: str | None) -> Manifest:
    data = data_dir()
    data.mkdir(parents=True, exist_ok=True)
    build_version: str | None = None
    if source_root is not None:
        build_version = windows_file_version(source_root / VERSION_EXE) or "unknown"
        stamp = datetime.now(UTC).strftime("%Y%m%d")
        version = version or f"adem90-{build_version}-{stamp}-r1"
    elif version is None:
        versions = version_directories()
        if not versions:
            raise SystemExit("Нет ни одной версии пакета: укажите --source-root.")
        version = versions[-1]
    directory = data / version
    directory.mkdir(parents=True, exist_ok=True)
    previous: Manifest | None = None
    if (directory / MANIFEST_NAME).is_file():
        previous = load_manifest(directory)
    print(f"Версия пакета: {version}", flush=True)

    index_path = directory / SOURCE_INDEX
    if source_root is not None:
        print(f"Копирование базы из {source_root}", flush=True)
        result = copy_sources(source_root, directory)
        print(
            f"  файлов {len(result.files)}, {result.total_bytes / 1024 / 1024:.1f} МБ, "
            f"скопировано {result.copied}, пропущено исполняемых "
            f"{result.skipped_binaries}",
            flush=True,
        )
        files = list(result.files)
        index_sha256 = write_index(files, index_path)
    else:
        if not index_path.is_file():
            raise SystemExit(
                "В версии нет исходников: укажите --source-root или уберите --no-copy."
            )
        files = read_index(index_path)
        index_sha256 = sha256_file(index_path)
    source = SourceSummary(
        index=SOURCE_INDEX,
        files=len(files),
        bytes=sum(item.size for item in files),
        sha256=index_sha256,
        databases=sum(
            1 for item in files if item.path.lower().endswith(DATABASE_SUFFIXES)
        ),
        included=list(INCLUDED_TREES),
        excluded=dict(EXCLUDED_TREES),
        skipped_suffixes=list(SKIPPED_SUFFIXES),
    )

    print("Нормализация баз MDB", flush=True)
    entries = normalize_databases(directory, files)
    print("Нормализация форм паспортов", flush=True)
    forms = normalize_forms(directory)
    print("Нормализация текстовых таблиц", flush=True)
    tables = normalize_ref_tables(directory)
    all_entries = [
        *((entry, "database", "") for entry in entries),
        *((entry, "form", title) for entry, title in forms),
        *((entry, "table", "") for entry in tables),
    ]
    normalized = sorted(
        (
            NormalizedFileDef(
                file=entry.file,
                sha256=entry.sha256,
                size=entry.size,
                rows=entry.rows,
                tables=(
                    [
                        NormalizedTableDef(name=name, rows=rows)
                        for name, rows in entry.tables
                    ]
                    if kind == "database"
                    else []
                ),
                source_sha256=entry.source_sha256,
                sources=list(entry.sources),
                kind=kind,
                title=title,
            )
            for entry, kind, title in all_entries
        ),
        key=lambda item: item.file,
    )
    manifest = Manifest(
        version=version,
        created_on=datetime.now(UTC).date(),
        source_build=build_version
        or (previous.source_build if previous is not None else "unknown"),
        source_root=(
            str(source_root)
            if source_root is not None
            else (previous.source_root if previous is not None else "")
        ),
        source=source,
        normalized=normalized,
        required_normalized=[
            entry.file
            for entry in normalized
            if entry.kind == "database" and _is_required(entry.sources[0])
        ],
        groups=list(GROUPS),
        controls=list(CONTROLS),
        content_sha256=_content_sha256(normalized),
    )
    (directory / MANIFEST_NAME).write_text(
        manifest.model_dump_json(indent=1), encoding="utf-8"
    )
    total = sum(entry.size for entry in normalized) / 1024 / 1024
    print(
        f"Манифест записан: баз {sum(e.kind == 'database' for e in normalized)}, "
        f"форм {len(forms)}, таблиц {len(tables)}, "
        f"строк {manifest.rows}, выгрузки {total:.1f} МБ",
        flush=True,
    )
    return manifest


def normalize_forms(directory: Path) -> list[tuple[NormalizedEntry, str]]:
    """Нормализует формы паспортов ``OborPasport*.ini`` (кодировка CP866)."""
    out_dir = directory / NORMALIZED_DIR
    result: list[tuple[NormalizedEntry, str]] = []
    for kind, names in FORM_FILES.items():
        for name in names:
            source = directory / SOURCE_DIR / FORMS_DIR / name
            if not source.is_file():
                raise SystemExit(f"Нет формы паспорта: {FORMS_DIR}/{name}")
            rel = f"{FORMS_DIR}/{name}"
            form = load_form(source, kind=kind, source=rel)
            result.append((write_form(form, source, out_dir), form.title))
    for kind, (folder, name) in EXTRA_FORMS.items():
        source = directory / SOURCE_DIR / folder / name
        if not source.is_file():
            raise SystemExit(f"Нет формы: {folder}/{name}")
        rel = f"{folder}/{name}"
        form = load_form(source, kind=kind, source=rel)
        result.append((write_form(form, source, out_dir), form.title))
    return result


def normalize_ref_tables(directory: Path) -> list[NormalizedEntry]:
    """Нормализует текстовые справочные таблицы ADEM (кодировка CP866)."""
    out_dir = directory / NORMALIZED_DIR
    result: list[NormalizedEntry] = []
    for rel in REF_TABLES:
        source = directory / SOURCE_DIR / rel
        if not source.is_file():
            raise SystemExit(f"Нет справочной таблицы: {rel}")
        table = load_ref_table(source, source=rel)
        result.append(write_ref_table(table, source, out_dir))
    return result


def verify(version: str | None, deep: bool) -> int:
    versions = [version] if version else available_versions()
    if not versions:
        print("Версии пакета не найдены.", flush=True)
        return 1
    failed = False
    for name in versions:
        check = verify_package(package_dir(name), deep_source=deep)
        status = "OK" if check.ok else "ОШИБКИ"
        note = "" if check.source_available else " (source отсутствует)"
        print(
            f"{name}: {status}; выгрузок {check.normalized_checked}, "
            f"исходников {check.source_checked}{note}",
            flush=True,
        )
        for problem in check.problems:
            failed = True
            print(f"  - {problem}", flush=True)
        for code, missing in check.broken_groups.items():
            print(f"  группа {code}: нет точек входа {missing}", flush=True)
    return int(failed)


def import_draft(version: str | None) -> int:
    """Загружает версию в PostgreSQL черновиком и печатает отчёт импорта.

    Публикация — отдельное действие администратора через API
    (POST /api/v1/adem90/packages/{id}/publish): она меняет ревизию НСИ.
    """
    import asyncio

    from app.db.session import session_factory
    from app.repositories.uow import UnitOfWork
    from app.services.adem90_service import Adem90Service, AdemPackageError

    versions = available_versions()
    version = version or (versions[-1] if versions else None)
    if version is None:
        print("Версии пакета не найдены.", flush=True)
        return 1

    async def run() -> int:
        async with session_factory() as session, UnitOfWork(session) as uow:
            try:
                result = await Adem90Service(uow).import_package(version)
            except AdemPackageError as error:
                print(f"Импорт не выполнен: {error}", flush=True)
                for problem in getattr(error, "problems", None) or []:
                    print(f"  - {problem}", flush=True)
                return 1
        package, report = result.package, result.package.report
        completeness, nsi, changes = (
            report["completeness"],
            report["nsi"],
            report["changes"],
        )
        state = "Без изменений" if result.unchanged else "Загружено"
        print(
            f"{state}: версия {package.version}, id {package.id}, "
            f"статус {package.status}",
            flush=True,
        )
        print(
            f"  баз {completeness['databases']}, таблиц {completeness['tables']}, "
            f"строк считано {completeness['rows_read']}, "
            f"загружено {completeness['rows_loaded']}, "
            f"пустых таблиц {completeness['empty_tables']}",
            flush=True,
        )
        quality = report["quality"]
        print(
            f"  целостность {'OK' if report['integrity']['ok'] else 'ОШИБКИ'}; "
            f"неизвестных единиц {len(quality['unknown_units'])}; "
            f"незаполненных обязательных полей {len(quality['missing_required'])}",
            flush=True,
        )
        print(
            f"  НСИ: ревизия {nsi['revision']}, материалы {nsi['materials']}, "
            f"станки {nsi['work_centers']}; совпадений {nsi['match']}, "
            f"конфликтов {nsi['conflict']}, только ADEM {nsi['adem_only']}, "
            f"только проект {nsi['project_only']}",
            flush=True,
        )
        print(
            f"  изменения против '{changes['compared_with']}': "
            f"+{changes['tables_added']} / -{changes['tables_removed']} / "
            f"~{changes['tables_changed']} таблиц",
            flush=True,
        )
        for finding in package.findings:
            if finding.status == "conflict":
                print(
                    f"  КОНФЛИКТ {finding.code}: проект "
                    f"{finding.project_value} {finding.project_unit or ''} | "
                    f"ADEM {finding.adem_value} {finding.adem_unit or ''} | "
                    f"{finding.note or ''}",
                    flush=True,
                )
        return 0

    return asyncio.run(run())


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    build_parser = commands.add_parser("build", help="собрать версию пакета")
    build_parser.add_argument("--source-root", type=Path, default=None)
    build_parser.add_argument(
        "--no-copy",
        action="store_true",
        help="не копировать исходники, нормализовать уже скопированные",
    )
    build_parser.add_argument("--version", default=None)
    verify_parser = commands.add_parser("verify", help="проверить целостность пакета")
    verify_parser.add_argument("--deep", action="store_true")
    verify_parser.add_argument("--version", default=None)
    import_parser = commands.add_parser(
        "import", help="загрузить версию в PostgreSQL черновиком"
    )
    import_parser.add_argument("--version", default=None)
    args = parser.parse_args()
    if args.command == "build":
        source_root = None if args.no_copy else args.source_root
        if source_root is None and not args.no_copy and DEFAULT_SOURCE_ROOT.is_dir():
            source_root = DEFAULT_SOURCE_ROOT
        build(source_root, args.version)
        return
    if args.command == "import":
        raise SystemExit(import_draft(args.version))
    raise SystemExit(verify(args.version, args.deep))


if __name__ == "__main__":
    try:
        main()
    except MdbUnavailable as error:
        raise SystemExit(str(error)) from error
