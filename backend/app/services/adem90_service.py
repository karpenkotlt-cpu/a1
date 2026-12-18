"""Версии пакета ADEM90: загрузка выгрузок в PostgreSQL и публикация.

Импорт читает ``normalized/`` версии, сверяет манифест и пишет таблицы со
строками одной транзакцией. Черновик можно пересобирать: строки той же версии
заменяются, дублей не появляется. Публикация делает версию единственной
действующей и меняет общую ревизию НСИ.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from sqlalchemy import insert

from app.adem90.common import sha256_file, sha256_text
from app.adem90.compare import (
    COMMON_SOURCE,
    REREZ_SOURCE,
    Finding,
    ProjectMachine,
    ProjectMaterial,
    compare_machines,
    compare_materials,
    finding_stats,
)
from app.adem90.groups import REQUIRED_SOURCE_PREFIXES
from app.adem90.manifest import MANIFEST_NAME, NORMALIZED_DIR, Manifest
from app.adem90.normalize import read_normalized
from app.adem90.package import (
    PackageCheck,
    load_manifest,
    package_dir,
    verify_package,
)
from app.adem90.quality import missing_required, unknown_units
from app.db.models import AdemPackage, AdemRow, AdemTable, Material, User, WorkCenter
from app.db.models.enums import AdemPackageStatus
from app.domain.dto.adem90 import (
    AdemDecisionDTO,
    AdemImportResultDTO,
    AdemPackageDTO,
    AdemPackageSummaryDTO,
    AdemRowsDTO,
    AdemTableDTO,
)
from app.repositories.uow import UnitOfWork
from app.services.nsi_audit import log_nsi_change

_ROW_BATCH = 5000
_CHANGE_PREVIEW = 50
_LIST_PREVIEW = 60
_DECISION_KEYS = ("resolution", "decided_value", "decision_note", "decided_by")
_WORKING_PREFIXES = tuple(prefix.casefold() for prefix in REQUIRED_SOURCE_PREFIXES)


class AdemPackageError(Exception):
    """Ошибки работы с версиями пакета; текст безопасен для ответа API."""


class AdemPackageNotFoundError(AdemPackageError):
    pass


class AdemPackageIntegrityError(AdemPackageError):
    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("Пакет не прошёл проверку целостности.")
        self.problems = list(problems)


class AdemPackageImmutableError(AdemPackageError):
    pass


class AdemFindingNotFoundError(AdemPackageError):
    pass


def package_directory(version: str) -> Path:
    return package_dir(version)


@dataclass(frozen=True)
class _LoadedTable:
    source_path: str
    source_sha256: str
    position: int
    name: str
    columns: list[dict[str, Any]]
    key: list[str]
    rows: list[list[Any]]
    content_sha256: str

    @property
    def row_count(self) -> int:
        return len(self.rows)

    def as_dicts(self) -> list[dict[str, Any]]:
        names = [column["name"] for column in self.columns]
        return [dict(zip(names, row, strict=True)) for row in self.rows]


def _load_tables(directory: Path, manifest: Manifest) -> list[_LoadedTable]:
    loaded: list[_LoadedTable] = []
    for entry in manifest.normalized:
        if entry.kind != "database":
            continue
        payload = read_normalized(directory / NORMALIZED_DIR / entry.file)
        for position, table in enumerate(payload["tables"]):
            rows = table["rows"]
            loaded.append(
                _LoadedTable(
                    source_path=entry.sources[0],
                    source_sha256=entry.source_sha256,
                    position=position,
                    name=table["name"],
                    columns=table["columns"],
                    key=list(table["key"]),
                    rows=rows,
                    content_sha256=sha256_text(
                        json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
                    ),
                )
            )
    return loaded


def _source_tables(
    loaded: Sequence[_LoadedTable], source: str
) -> dict[str, list[dict[str, Any]]]:
    return {
        table.name: table.as_dicts()
        for table in loaded
        if table.source_path.casefold() == source.casefold()
    }


def _matches(path: str, keys: Iterable[str]) -> bool:
    return any(fnmatchcase(path, key) or path.startswith(key + "/") for key in keys)


def _group_rows(
    manifest: Manifest, loaded: Sequence[_LoadedTable]
) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for group in manifest.groups:
        keys = [entry.casefold().rstrip("/") for entry in group.entries]
        tables = [
            table for table in loaded if _matches(table.source_path.casefold(), keys)
        ]
        groups.append(
            {
                "code": group.code,
                "title": group.title,
                "status": group.status,
                "tables": len(tables),
                "rows": sum(table.row_count for table in tables),
            }
        )
    return groups


def _changes(
    before: Sequence[AdemTable],
    after: Sequence[_LoadedTable],
    version: str | None,
) -> dict[str, Any]:
    old = {
        (table.source_path.casefold(), table.name.casefold()): (
            table.content_sha256,
            table.row_count,
        )
        for table in before
    }
    new = {
        (table.source_path.casefold(), table.name.casefold()): (
            table.content_sha256,
            table.row_count,
        )
        for table in after
    }
    added = sorted(key for key in new if key not in old)
    removed = sorted(key for key in old if key not in new)
    changed = sorted(key for key in new if key in old and new[key][0] != old[key][0])
    return {
        "compared_with": version,
        "tables_added": len(added),
        "tables_removed": len(removed),
        "tables_changed": len(changed),
        "rows_before": sum(value[1] for value in old.values()),
        "rows_after": sum(value[1] for value in new.values()),
        "preview": {
            name: [" · ".join(key) for key in keys[:_CHANGE_PREVIEW]]
            for name, keys in (
                ("added", added),
                ("removed", removed),
                ("changed", changed),
            )
        },
    }


def _report(
    manifest: Manifest,
    check: PackageCheck,
    loaded: Sequence[_LoadedTable],
    nsi: Mapping[str, Any],
    changes: Mapping[str, Any],
) -> dict[str, Any]:
    empty = [
        f"{table.source_path} · {table.name}" for table in loaded if not table.rows
    ]
    tables = [
        (table.source_path, table.name, table.columns, table.rows) for table in loaded
    ]
    # Качество оценивается по рабочей базе: языковые копии справочников
    # повторяют те же таблицы и только размножали бы одни и те же замечания.
    working = [
        table for table in tables if table[0].casefold().startswith(_WORKING_PREFIXES)
    ]
    return {
        "integrity": {
            "ok": check.ok,
            "problems": list(check.problems),
            "normalized_checked": check.normalized_checked,
            "source_checked": check.source_checked,
            "source_available": check.source_available,
            "broken_groups": dict(check.broken_groups),
        },
        "completeness": {
            "databases": sum(
                1 for entry in manifest.normalized if entry.kind == "database"
            ),
            "forms": len(manifest.forms),
            "tables": len(loaded),
            "rows_read": manifest.rows,
            "rows_loaded": sum(table.row_count for table in loaded),
            "empty_tables": len(empty),
            "empty_table_list": empty[:_LIST_PREVIEW],
            "required_files": list(manifest.required_normalized),
            "groups": _group_rows(manifest, loaded),
        },
        "quality": {
            "scope": list(REQUIRED_SOURCE_PREFIXES),
            "unknown_units": unknown_units(working),
            "missing_required": missing_required(working),
        },
        "nsi": dict(nsi),
        "changes": dict(changes),
    }


def _summary(package: AdemPackage, is_current: bool) -> AdemPackageSummaryDTO:
    conflicts = [
        finding for finding in package.findings if finding.get("status") == "conflict"
    ]
    return AdemPackageSummaryDTO(
        id=package.id,
        version=package.version,
        status=str(package.status),
        is_current=is_current,
        source_build=package.source_build,
        content_sha256=package.content_sha256,
        table_count=package.table_count,
        row_count=package.row_count,
        nsi_revision=package.nsi_revision,
        created_at=package.created_at,
        published_at=package.published_at,
        conflicts_total=len(conflicts),
        conflicts_open=sum(1 for finding in conflicts if not finding.get("resolution")),
    )


def _table_dto(table: AdemTable) -> AdemTableDTO:
    return AdemTableDTO(
        id=table.id,
        source_path=table.source_path,
        table_name=table.name,
        position=table.position,
        row_count=table.row_count,
        key_columns=list(table.key_columns),
        columns=list(table.columns),
    )


def _with_decisions(
    findings: Sequence[Finding], previous: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for finding in findings:
        item = finding.as_dict()
        old = previous.get(finding.code, {})
        for key in _DECISION_KEYS:
            if old.get(key) is not None:
                item[key] = old[key]
        result.append(item)
    return result


def _project_materials(materials: Iterable[Material]) -> list[ProjectMaterial]:
    return [
        ProjectMaterial(
            id=material.id,
            grade=material.grade,
            gost=material.gost,
            iso_group=material.iso_group,
            density_g_cm3=material.density_g_cm3,
            machinability_factor=material.machinability_factor,
        )
        for material in materials
    ]


def _project_machines(centers: Iterable[WorkCenter]) -> list[ProjectMachine]:
    return [
        ProjectMachine(
            id=center.id,
            code=center.code,
            name=center.name,
            max_turning_diameter_mm=center.max_turning_diameter_mm,
            spindle_power_kw=center.spindle_power_kw,
            max_rpm=center.max_rpm,
        )
        for center in centers
        if center.is_active and center.deleted_at is None
    ]


class Adem90Service:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_packages(self) -> list[AdemPackageSummaryDTO]:
        packages = await self._uow.adem_packages.list_ordered()
        current = await self._uow.adem_packages.current()
        return [
            _summary(package, current is not None and current.id == package.id)
            for package in packages
        ]

    async def current_package(self) -> AdemPackageDTO | None:
        current = await self._uow.adem_packages.current()
        return None if current is None else await self._detail(current)

    async def get_package(self, package_id: int) -> AdemPackageDTO | None:
        package = await self._uow.adem_packages.get(package_id)
        return None if package is None else await self._detail(package)

    async def _detail(self, package: AdemPackage) -> AdemPackageDTO:
        current = await self._uow.adem_packages.current()
        summary = _summary(package, current is not None and current.id == package.id)
        return AdemPackageDTO(
            **summary.model_dump(),
            report=dict(package.report),
            findings=list(package.findings),
        )

    async def list_tables(
        self, package_id: int, source: str | None = None
    ) -> list[AdemTableDTO] | None:
        if await self._uow.adem_packages.get(package_id) is None:
            return None
        tables = await self._uow.adem_tables.list_for_package(package_id)
        if source:
            tables = [
                table
                for table in tables
                if source.casefold() in table.source_path.casefold()
            ]
        return [_table_dto(table) for table in tables]

    async def table_rows(
        self, table_id: int, *, offset: int = 0, limit: int = 100
    ) -> AdemRowsDTO | None:
        table = await self._uow.adem_tables.get(table_id)
        if table is None:
            return None
        rows = await self._uow.adem_tables.rows(table_id, offset=offset, limit=limit)
        return AdemRowsDTO(
            table=_table_dto(table),
            offset=offset,
            limit=limit,
            rows=[dict(row.data) for row in rows],
        )

    async def import_package(
        self, version: str, user: User | None = None
    ) -> AdemImportResultDTO:
        directory = package_directory(version)
        check = verify_package(directory)
        if not check.ok:
            raise AdemPackageIntegrityError(check.problems)
        manifest = load_manifest(directory)
        existing = await self._uow.adem_packages.get_by_version(version)
        if existing is not None and existing.status != AdemPackageStatus.DRAFT:
            if existing.content_sha256 == manifest.content_sha256:
                return AdemImportResultDTO(
                    unchanged=True, package=await self._detail(existing)
                )
            raise AdemPackageImmutableError(
                "Версия уже опубликована. Для изменений соберите новую версию пакета."
            )
        loaded = _load_tables(directory, manifest)
        rows_total = sum(table.row_count for table in loaded)
        unchanged = (
            existing is not None
            and existing.content_sha256 == manifest.content_sha256
            and existing.row_count == rows_total
        )
        if unchanged and existing is not None:
            package = existing
        else:
            package = await self._replace_draft(
                existing, manifest, directory, user, loaded, rows_total
            )
        findings, nsi = await self._findings(loaded, package.findings)
        current = await self._uow.adem_packages.current()
        changes = _changes([], loaded, None)
        if current is not None and current.id != package.id:
            changes = _changes(
                await self._uow.adem_tables.list_for_package(current.id),
                loaded,
                current.version,
            )
        package.findings = findings
        package.report = _report(
            manifest,
            check,
            loaded,
            {
                **nsi,
                **finding_stats(findings),
                "revision": await self._uow.nsi_revision(),
            },
            changes,
        )
        await self._uow.commit()
        return AdemImportResultDTO(
            unchanged=unchanged, package=await self._detail(package)
        )

    async def _replace_draft(
        self,
        existing: AdemPackage | None,
        manifest: Manifest,
        directory: Path,
        user: User | None,
        loaded: Sequence[_LoadedTable],
        rows_total: int,
    ) -> AdemPackage:
        session = self._uow.session
        if existing is not None:
            await self._uow.adem_tables.delete_for_package(existing.id)
            package = existing
        else:
            package = AdemPackage(version=manifest.version)
            session.add(package)
        package.content_sha256 = manifest.content_sha256
        package.manifest_sha256 = sha256_file(directory / MANIFEST_NAME)
        package.source_build = manifest.source_build
        package.table_count = len(loaded)
        package.row_count = rows_total
        if user is not None:
            package.created_by_id = user.id
        await session.flush()
        tables = [
            AdemTable(
                package_id=package.id,
                source_path=table.source_path,
                source_sha256=table.source_sha256,
                name=table.name,
                position=table.position,
                key_columns=table.key,
                columns=table.columns,
                row_count=table.row_count,
                content_sha256=table.content_sha256,
            )
            for table in loaded
        ]
        session.add_all(tables)
        await session.flush()
        for model, table in zip(tables, loaded, strict=True):
            await self._store_rows(model, table)
        return package

    async def _store_rows(self, model: AdemTable, table: _LoadedTable) -> None:
        names = [column["name"] for column in table.columns]
        batch: list[dict[str, Any]] = []
        for row_no, row in enumerate(table.rows):
            batch.append(
                {
                    "table_id": model.id,
                    "row_no": row_no,
                    "data": dict(zip(names, row, strict=True)),
                }
            )
            if len(batch) >= _ROW_BATCH:
                await self._uow.session.execute(insert(AdemRow), batch)
                batch = []
        if batch:
            await self._uow.session.execute(insert(AdemRow), batch)

    async def _findings(
        self, loaded: Sequence[_LoadedTable], previous: Sequence[Mapping[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        materials = _project_materials(await self._uow.materials.list_all())
        machines = _project_machines(await self._uow.work_centers.list_all())
        findings = [
            *compare_materials(materials, _source_tables(loaded, COMMON_SOURCE)),
            *compare_machines(machines, _source_tables(loaded, REREZ_SOURCE)),
        ]
        decisions = {
            str(item.get("code")): item
            for item in previous
            if item.get("code") and item.get("resolution")
        }
        return _with_decisions(findings, decisions), {
            "materials": len(materials),
            "work_centers": len(machines),
        }

    async def decide(
        self,
        package_id: int,
        code: str,
        decision: AdemDecisionDTO,
        user: User | None = None,
    ) -> AdemPackageDTO:
        package = await self._require(package_id)
        if package.status == AdemPackageStatus.PUBLISHED:
            raise AdemPackageImmutableError(
                "Версия опубликована: решение можно изменить только в черновике."
            )
        findings = [dict(item) for item in package.findings]
        index = next(
            (
                position
                for position, item in enumerate(findings)
                if item.get("code") == code
            ),
            None,
        )
        if index is None:
            raise AdemFindingNotFoundError(f"Наблюдение {code} не найдено.")
        findings[index].update(
            {
                "resolution": decision.resolution,
                "decided_value": decision.value,
                "decision_note": decision.note,
                "decided_by": user.email if user is not None else None,
            }
        )
        package.findings = findings
        await self._uow.commit()
        return await self._detail(package)

    async def publish(
        self, package_id: int, user: User | None = None
    ) -> AdemPackageDTO:
        package = await self._require(package_id)
        if package.status == AdemPackageStatus.PUBLISHED:
            return await self._detail(package)
        check = verify_package(package_directory(package.version))
        if not check.ok:
            raise AdemPackageIntegrityError(check.problems)
        current = await self._uow.adem_packages.current()
        if current is not None and current.id != package.id:
            current.status = AdemPackageStatus.RETIRED
        package.status = AdemPackageStatus.PUBLISHED
        package.published_at = datetime.now(UTC)
        package.nsi_revision = await self._uow.nsi_revision(lock=True) + 1
        conflicts = [
            item for item in package.findings if item.get("status") == "conflict"
        ]
        log_nsi_change(
            self._uow.session,
            "adem_package",
            package.id,
            {
                "action": "publish",
                "version": package.version,
                "content_sha256": package.content_sha256,
                "replaces": None if current is None else current.version,
                "conflicts": len(conflicts),
                "undecided": sum(1 for item in conflicts if not item.get("resolution")),
            },
        )
        await self._uow.commit_nsi()
        return await self._detail(package)

    async def delete_package(self, package_id: int) -> bool:
        package = await self._uow.adem_packages.get(package_id)
        if package is None:
            return False
        if package.status == AdemPackageStatus.PUBLISHED:
            raise AdemPackageImmutableError(
                "Действующую версию нельзя удалить: сначала опубликуйте другую."
            )
        await self._uow.adem_tables.delete_for_package(package.id)
        await self._uow.session.delete(package)
        await self._uow.commit()
        return True

    async def _require(self, package_id: int) -> AdemPackage:
        package = await self._uow.adem_packages.get(package_id)
        if package is None:
            raise AdemPackageNotFoundError("Версия пакета не найдена.")
        return package
