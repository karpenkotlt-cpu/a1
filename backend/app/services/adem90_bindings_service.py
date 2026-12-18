"""Привязки объектов НСИ к строкам пакета ADEM.

Привязку подтверждает человек: сервис предлагает кандидатов по марке, модели,
обозначению или размеру и хранит технические поля строки в привязке. Расчёт
читает действующие значения по правилу плана: подтверждённое значение
конкретного станка, затем паспорт модели ADEM, иначе — значения нет.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from app.adem90.compare import (
    COMMON_SOURCE,
    match_material_rows,
    number,
    table_named,
    text_number,
    trim,
    with_tables,
)
from app.adem90.forms import read_form
from app.adem90.manifest import NORMALIZED_DIR
from app.adem90.materials import (
    MAIN_SOURCE,
    ROUND_TABLE,
    TOOL_TABLES,
    build_material,
    material_fields,
    round_assortment,
    tool_candidates,
)
from app.adem90.package import load_manifest
from app.adem90.passports import (
    FORM_LINKS,
    MACHINE_KINDS,
    PASSPORT_SOURCE,
    PASSPORT_TABLES,
    ResolvedLimit,
    build_passport,
    passport_fields,
    passport_rows,
    resolve_limits,
    suggest_passports,
)
from app.db.models import (
    AdemBinding,
    AdemPackage,
    Material,
    MaterialAssortment,
    User,
    WorkCenter,
)
from app.domain.dto.adem90 import (
    AdemAssortmentDTO,
    AdemBindingCreateDTO,
    AdemBindingDTO,
    AdemBoundObjectDTO,
    AdemCandidateDTO,
    AdemFormFieldDTO,
    AdemPassportDTO,
    AdemPassportFormDTO,
    AdemSourceDTO,
)
from app.repositories.uow import UnitOfWork
from app.services import adem90_service
from app.services.adem90_service import AdemPackageError
from app.services.nsi_audit import log_nsi_change
from app.services.tool_registry_service import ToolRegistryService

Row = Mapping[str, Any]

COMMON_TABLES = (
    "MATMAIN",
    "MATMARKA",
    "NAMEMATERIAL",
    "GOST",
    "NAMEGROUPMAT",
    "GROUPISO",
    "BASEGROUPISO",
    ROUND_TABLE,
    "SORTAMENTNAME",
)
TOOL_TABLES_ALL = ("INSTRREZH", *TOOL_TABLES.values())
PASSPORT_TABLES_ALL = tuple(PASSPORT_TABLES.values())
# Таблица паспорта → группа станков.
KIND_BY_TABLE = {table: kind for kind, table in PASSPORT_TABLES.items()}
# Таблица → канонический источник в пакете.
SOURCE_BY_TABLE: dict[str, str] = {
    **{name: PASSPORT_SOURCE for name in PASSPORT_TABLES_ALL},
    **{name: MAIN_SOURCE for name in TOOL_TABLES_ALL},
    ROUND_TABLE: COMMON_SOURCE,
    "MATMAIN": COMMON_SOURCE,
}
_SUGGESTION_LIMIT = 10


class AdemBindingError(AdemPackageError):
    """Привязка невозможна; текст безопасен для ответа API."""


def _text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _form_number(source: str) -> int:
    """Номер формы в имени файла: OborPasportShlif12.ini → 12; нет номера → 0."""
    digits = re.search(r"(\d+)(?=\.[^.]+$)", source.split("/")[-1])
    return int(digits[1]) if digits else 0


def _marka_index(common: Mapping[str, Sequence[Row]]) -> dict[Any, Any]:
    return {
        row.get("KOD_ID"): row.get("MATMARKA")
        for row in table_named(common, "MATMARKA")
    }


def center_limits(
    center: WorkCenter, fields: Mapping[str, Any] | None
) -> dict[str, ResolvedLimit]:
    """Действующие лимиты станка: карточка проекта, затем паспорт ADEM."""
    project: dict[str, Decimal | None] = {
        "max_turning_diameter_mm": center.max_turning_diameter_mm,
        "max_rpm": Decimal(center.max_rpm) if center.max_rpm else None,
        "spindle_power_kw": center.spindle_power_kw,
        "workspace_x_mm": center.workspace_x_mm,
        "workspace_y_mm": center.workspace_y_mm,
        "workspace_z_mm": center.workspace_z_mm,
    }
    if fields:
        return resolve_limits(project, fields)
    return {
        name: ResolvedLimit(value, "project" if value is not None else None)
        for name, value in project.items()
    }


class AdemBindingService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow
        self._cache: dict[str, Mapping[str, Sequence[Row]]] = {}
        self._forms: list[AdemPassportFormDTO] | None = None

    # ---- опубликованная версия пакета -------------------------------------

    async def _package(self) -> AdemPackage | None:
        return await self._uow.adem_packages.current()

    async def _require_package(self) -> AdemPackage:
        package = await self._package()
        if package is None:
            raise AdemBindingError("Нет опубликованной версии пакета ADEM.")
        return package

    async def _tables(
        self, source: str, names: Sequence[str]
    ) -> Mapping[str, Sequence[Row]]:
        """Таблицы опубликованной версии по источнику; ключи — в нижнем регистре."""
        key = source.casefold()
        if key not in self._cache:
            package = await self._package()
            loaded: dict[str, list[dict[str, Any]]] = {}
            if package is not None:
                tables = await self._uow.adem_tables.named(package.id, source, names)
                rows = await self._uow.adem_tables.dict_rows(
                    [table.id for table in tables]
                )
                loaded = {table.name: rows.get(table.id, []) for table in tables}
            self._cache[key] = with_tables(loaded)
        return self._cache[key]

    async def _common(self) -> Mapping[str, Sequence[Row]]:
        return await self._tables(COMMON_SOURCE, COMMON_TABLES)

    async def _passports(self) -> Mapping[str, Sequence[Row]]:
        return await self._tables(PASSPORT_SOURCE, PASSPORT_TABLES_ALL)

    async def _tools(self) -> Mapping[str, Sequence[Row]]:
        return await self._tables(MAIN_SOURCE, TOOL_TABLES_ALL)

    async def _row(
        self, package: AdemPackage, source: str, table_name: str, row_key: int
    ) -> dict[str, Any]:
        tables = await self._uow.adem_tables.named(package.id, source, [table_name])
        rows = await self._uow.adem_tables.dict_rows([item.id for item in tables])
        for item in tables:
            for row in rows.get(item.id, []):
                if number(row.get("KOD_ID")) == Decimal(row_key):
                    return row
        raise AdemBindingError(
            "Строка не найдена в опубликованной версии пакета "
            f"({source} · {table_name} · KOD_ID {row_key})."
        )

    # ---- формы и паспорта --------------------------------------------------

    async def forms(self) -> list[AdemPassportFormDTO]:
        if self._forms is not None:
            return self._forms
        package = await self._package()
        forms: list[AdemPassportFormDTO] = []
        if package is not None:
            directory = adem90_service.package_directory(package.version)
            for entry in load_manifest(directory).forms:
                path = directory / NORMALIZED_DIR / entry.file
                if not path.is_file():
                    continue
                form = read_form(path)
                links = FORM_LINKS.get(form.kind, {})
                forms.append(
                    AdemPassportFormDTO(
                        kind=form.kind,
                        title=form.title,
                        source=form.source,
                        fields=[
                            AdemFormFieldDTO(
                                label=field.label,
                                key=field.key,
                                control=field.control,
                                reference=field.reference,
                                default=field.default,
                                hint=field.hint,
                                adem_path=links.get(field.key),
                            )
                            for field in form.fields
                        ],
                    )
                )
        self._forms = forms
        return forms

    async def _form_for(
        self, kind: str, group: str | None
    ) -> AdemPassportFormDTO | None:
        # Формы шлифовальных станков пронумерованы по группам (Shlif5 — кругло-
        # шлифовальные), а в манифесте отсортированы по имени файла: порядок
        # восстанавливается по номеру в имени.
        forms = sorted(
            (form for form in await self.forms() if form.kind == kind),
            key=lambda form: _form_number(form.source),
        )
        if kind == "grinding" and group and group[:1].isdigit():
            index = int(group.split(" ")[0]) - 1
            if 0 <= index < len(forms):
                return forms[index]
        return forms[0] if forms else None

    async def _bound_objects(self, binding: AdemBinding) -> list[AdemBoundObjectDTO]:
        if binding.entity != "work_center":
            return []
        center = await self._uow.work_centers.get(binding.entity_id)
        if center is None:
            return []
        return [
            AdemBoundObjectDTO(
                entity="work_center",
                entity_id=center.id,
                code=center.code,
                name=center.name,
            )
        ]

    async def passports(
        self, kind: str, query: str | None = None
    ) -> list[AdemPassportDTO]:
        if kind not in PASSPORT_TABLES:
            raise AdemBindingError("Неизвестная группа паспортов.")
        needle = (query or "").strip().casefold()
        result: list[AdemPassportDTO] = []
        for row in passport_rows(kind, await self._passports()):
            hay = f"{row.get('MODEL_TIP')} {row.get('GRUPPA') or ''}".casefold()
            if needle and needle not in hay:
                continue
            row_key = int(row.get("KOD_ID") or 0)
            bound = await self._uow.adem_bindings.bound_targets(
                PASSPORT_TABLES[kind], [row_key]
            )
            objects: list[AdemBoundObjectDTO] = []
            for binding in bound.get(row_key, ()):
                objects.extend(await self._bound_objects(binding))
            result.append(
                AdemPassportDTO(
                    kind=kind,
                    source_path=PASSPORT_SOURCE,
                    table_name=PASSPORT_TABLES[kind],
                    row_key=row_key,
                    model=str(row.get("MODEL_TIP") or ""),
                    group=_text(row.get("GRUPPA")),
                    fields=passport_fields(build_passport(kind, row)),
                    bound_to=objects,
                )
            )
        return result

    # ---- предложения -------------------------------------------------------

    async def _bound_keys(self, entity: str, entity_id: int) -> set[tuple[str, int]]:
        return {
            (binding.table_name.upper(), binding.row_key)
            for binding in await self._uow.adem_bindings.list_all(entity, entity_id)
        }

    async def suggestions(
        self, entity: str, entity_id: int, *, broad: bool = False
    ) -> list[AdemCandidateDTO]:
        if entity == "material":
            material = await self._uow.materials.get(entity_id)
            if material is None:
                raise AdemBindingError("Материал не найден.")
            return self._material_candidates(
                material, await self._bound_keys(entity, entity_id)
            )
        if entity == "work_center":
            center = await self._uow.work_centers.get(entity_id)
            if center is None:
                raise AdemBindingError("Рабочий центр не найден.")
            return await self._center_candidates(
                center, await self._bound_keys(entity, entity_id), broad=broad
            )
        if entity == "tool":
            return await self._tool_candidates(entity_id)
        if entity == "assortment":
            return await self._assortment_candidates(entity_id)
        raise AdemBindingError("Неизвестный тип объекта для привязки.")

    def _material_candidates(
        self, material: Material, bound: set[tuple[str, int]]
    ) -> list[AdemCandidateDTO]:
        common = self._cache.get(COMMON_SOURCE.casefold())
        if common is None:
            raise AdemBindingError("Нет опубликованной версии пакета ADEM.")
        matmain = table_named(common, "MATMAIN")
        marka = _marka_index(common)
        gost = {row.get("KOD_ID"): row for row in table_named(common, "GOST")}
        result: list[AdemCandidateDTO] = []
        for row in match_material_rows(matmain, marka, material.grade):
            key = int(row.get("KOD_ID") or 0)
            fields = material_fields(build_material([row], common))
            standard = gost.get(row.get("STANDARD"), {}).get("STANDARD")
            result.append(
                AdemCandidateDTO(
                    source_path=COMMON_SOURCE,
                    table_name="MATMAIN",
                    row_key=key,
                    title=" · ".join(
                        part for part in (fields["marka"], standard) if part
                    ),
                    kind="material",
                    score=1,
                    fields=fields,
                    bound=("MATMAIN", key) in bound,
                )
            )
        return result[:_SUGGESTION_LIMIT]

    async def _center_candidates(
        self, center: WorkCenter, bound: set[tuple[str, int]], *, broad: bool
    ) -> list[AdemCandidateDTO]:
        kind = MACHINE_KINDS.get(str(center.machine_type))
        if kind is None:
            return []
        tables = await self._passports()
        matched = suggest_passports(kind, tables, center.name)
        rows = matched or (passport_rows(kind, tables) if broad else [])
        result: list[AdemCandidateDTO] = []
        for row in rows:
            key = int(row.get("KOD_ID") or 0)
            table = PASSPORT_TABLES[kind]
            result.append(
                AdemCandidateDTO(
                    source_path=PASSPORT_SOURCE,
                    table_name=table,
                    row_key=key,
                    title=" · ".join(
                        part
                        for part in (
                            str(row.get("MODEL_TIP") or ""),
                            _text(row.get("GRUPPA")),
                        )
                        if part
                    ),
                    kind=kind,
                    score=1 if matched else 0,
                    fields=passport_fields(build_passport(kind, row)),
                    bound=(table, key) in bound,
                )
            )
        return result[:_SUGGESTION_LIMIT]

    async def _tool_candidates(self, item_id: int) -> list[AdemCandidateDTO]:
        entries = await ToolRegistryService(self._uow).list_all()
        item = next((entry for entry in entries if entry.id == item_id), None)
        if item is None:
            raise AdemBindingError("Позиция реестра инструмента не найдена.")
        diameter = number(
            item.drill_diameter_mm
            if item.drill_diameter_mm is not None
            else item.milling_diameter_mm
        )
        bound = await self._bound_keys("tool", item_id)
        return [
            AdemCandidateDTO(
                source_path=MAIN_SOURCE,
                table_name=candidate["table"],
                row_key=int(candidate["row_key"]),
                title=str(candidate["designation"]),
                kind=str(candidate["kind"]),
                score=int(candidate["score"]),
                fields={
                    "designation": candidate["designation"],
                    "kind_title": candidate["kind_title"],
                    "dimensions": candidate["dimensions"],
                },
                bound=(candidate["table"], candidate["row_key"]) in bound,
                type=candidate["type"],
                dimensions=candidate["dimensions"],
            )
            for candidate in tool_candidates(
                await self._tools(), designation=item.designation, diameter=diameter
            )
        ]

    async def _assortment_candidates(self, row_id: int) -> list[AdemCandidateDTO]:
        own = await self._uow.session.get(MaterialAssortment, row_id)
        if own is None or own.size_mm is None:
            raise AdemBindingError("Строка сортамента не найдена.")
        common = await self._common()
        gost = {row.get("KOD_ID"): row for row in table_named(common, "GOST")}
        names = {row.get("KOD_ID"): row for row in table_named(common, "SORTAMENTNAME")}
        bound = await self._bound_keys("assortment", row_id)
        exact: list[AdemCandidateDTO] = []
        near: list[AdemCandidateDTO] = []
        for row in table_named(common, ROUND_TABLE):
            key = int(row.get("KOD_ID") or 0)
            diameter = number(row.get("D"))
            if diameter is None or abs(diameter - own.size_mm) > 2:
                continue
            parent = names.get(row.get("PARENTID"), {})
            standard = gost.get(parent.get("STANDARD"), {}).get("STANDARD")
            candidate = AdemCandidateDTO(
                source_path=COMMON_SOURCE,
                table_name=ROUND_TABLE,
                row_key=key,
                title=str(row.get("OBOZ") or ""),
                kind="assortment",
                score=2 if diameter == own.size_mm else 1,
                fields={
                    "diameter_mm": trim(diameter),
                    "mass_per_m": (
                        text_number(row.get("MASSA"))
                        if number(row.get("MASSA")) is not None
                        else None
                    ),
                    "standard": standard,
                },
                bound=(ROUND_TABLE, key) in bound,
            )
            (exact if diameter == own.size_mm else near).append(candidate)
        return (exact + near)[:_SUGGESTION_LIMIT]

    # ---- подтверждение и снятие привязки -----------------------------------

    async def bind(
        self, dto: AdemBindingCreateDTO, user: User | None = None
    ) -> AdemBindingDTO:
        package = await self._require_package()
        table = dto.table_name.upper()
        source = SOURCE_BY_TABLE.get(table)
        if source is None:
            raise AdemBindingError(
                "Таблица не относится к материалам, паспортам, "
                "инструменту или сортаменту."
            )
        if source.casefold() != dto.source_path.casefold():
            raise AdemBindingError("Источник указан неверно для этой таблицы.")
        row = await self._row(package, source, table, dto.row_key)
        fields, title = await self._describe(dto.entity, dto.entity_id, table, row)
        session = self._uow.session
        binding = await self._uow.adem_bindings.find(
            dto.entity, dto.entity_id, table, dto.row_key
        )
        if binding is None:
            binding = AdemBinding(
                entity=dto.entity,
                entity_id=dto.entity_id,
                table_name=table,
                row_key=dto.row_key,
            )
            session.add(binding)
        binding.source_path = source
        binding.package_id = package.id
        binding.title = title[:200]
        binding.fields = fields
        binding.confirmed_by_id = user.id if user is not None else None
        await session.flush()
        log_nsi_change(
            session,
            "adem_binding",
            binding.id,
            {
                "action": "bind",
                "entity": dto.entity,
                "entity_id": dto.entity_id,
                "title": title,
                "table": table,
                "row_key": dto.row_key,
                "package_version": package.version,
            },
        )
        await self._uow.commit_nsi()
        return self._dto(binding, package)

    async def _describe(
        self, entity: str, entity_id: int, table: str, row: Row
    ) -> tuple[dict[str, Any], str]:
        """Технические поля строки и заголовок привязки для объекта НСИ."""
        if entity == "material":
            if table != "MATMAIN":
                raise AdemBindingError("Материал связывается со строкой MATMAIN.")
            material = await self._uow.materials.get(entity_id)
            if material is None:
                raise AdemBindingError("Материал не найден.")
            fields = material_fields(build_material([row], await self._common()))
            return fields, str(fields["marka"])
        if entity == "work_center":
            kind = KIND_BY_TABLE.get(table)
            center = await self._uow.work_centers.get(entity_id)
            if center is None:
                raise AdemBindingError("Рабочий центр не найден.")
            if kind is None or MACHINE_KINDS.get(str(center.machine_type)) != kind:
                raise AdemBindingError(
                    "Паспорт принадлежит другой группе станков, "
                    "чем категория рабочего центра."
                )
            return passport_fields(build_passport(kind, row)), str(
                row.get("MODEL_TIP") or ""
            )
        if entity == "tool":
            if table not in TOOL_TABLES.values():
                raise AdemBindingError("Инструмент связывается с размерным рядом ADEM.")
            entries = await ToolRegistryService(self._uow).list_all()
            if entity_id not in {entry.id for entry in entries}:
                raise AdemBindingError("Позиция реестра инструмента не найдена.")
            kind = next(
                name for name, name_table in TOOL_TABLES.items() if name_table == table
            )
            dimensions = {
                column: str(text_number(row[column]))
                for column in ("D", "D1", "H", "B", "L", "Z", "R", "KM")
                if number(row.get(column)) is not None
            }
            return (
                {
                    "kind": kind,
                    "designation": str(row.get("OBOZ") or ""),
                    "dimensions": dimensions,
                },
                str(row.get("OBOZ") or ""),
            )
        if entity == "assortment":
            if table != ROUND_TABLE:
                raise AdemBindingError(
                    "Сортамент связывается со строкой SORTAMENT_KRUG."
                )
            return (
                {
                    "diameter_mm": (
                        text_number(row.get("D"))
                        if number(row.get("D")) is not None
                        else None
                    ),
                    "mass_per_m": (
                        text_number(row.get("MASSA"))
                        if number(row.get("MASSA")) is not None
                        else None
                    ),
                },
                str(row.get("OBOZ") or ""),
            )
        raise AdemBindingError("Неизвестный тип объекта для привязки.")

    async def unbind(self, binding_id: int) -> bool:
        binding = await self._uow.adem_bindings.get(binding_id)
        if binding is None:
            return False
        log_nsi_change(
            self._uow.session,
            "adem_binding",
            binding.id,
            {
                "action": "unbind",
                "entity": binding.entity,
                "entity_id": binding.entity_id,
                "title": binding.title,
            },
        )
        await self._uow.session.delete(binding)
        await self._uow.commit_nsi()
        return True

    def _dto(self, binding: AdemBinding, package: AdemPackage | None) -> AdemBindingDTO:
        return AdemBindingDTO(
            id=binding.id,
            entity=binding.entity,
            entity_id=binding.entity_id,
            package_version=(
                package.version
                if package is not None and binding.package_id == package.id
                else None
            ),
            source_path=binding.source_path,
            table_name=binding.table_name,
            row_key=binding.row_key,
            title=binding.title,
            fields=dict(binding.fields),
            confirmed_by_id=binding.confirmed_by_id,
            confirmed_at=binding.created_at,
        )

    # ---- происхождение в карточках НСИ ------------------------------------

    @staticmethod
    def _differences(
        package: AdemPackage, entity: str
    ) -> dict[int, list[dict[str, Any]]]:
        grouped: dict[int, list[dict[str, Any]]] = {}
        for finding in package.findings:
            if finding.get("entity") == entity:
                grouped.setdefault(int(finding.get("project_id") or 0), []).append(
                    finding
                )
        return grouped

    async def material_sources(
        self, materials: Sequence[Material]
    ) -> dict[int, AdemSourceDTO]:
        package = await self._package()
        if package is None or not materials:
            return {}
        await self._common()
        bindings = await self._uow.adem_bindings.for_entities(
            "material", [material.id for material in materials]
        )
        differences = self._differences(package, "material")
        result: dict[int, AdemSourceDTO] = {}
        for material in materials:
            own = bindings.get(material.id, [])
            bound = {(item.table_name.upper(), item.row_key) for item in own}
            result[material.id] = AdemSourceDTO(
                package_version=package.version,
                published_at=package.published_at,
                bindings=[self._dto(item, package) for item in own],
                differences=differences.get(material.id, []),
                suggestions=self._material_candidates(material, bound),
            )
        return result

    async def center_sources(
        self, centers: Sequence[WorkCenter]
    ) -> dict[int, AdemSourceDTO]:
        package = await self._package()
        if package is None or not centers:
            return {}
        await self._passports()
        bindings = await self._uow.adem_bindings.for_entities(
            "work_center", [center.id for center in centers]
        )
        differences = self._differences(package, "machine")
        result: dict[int, AdemSourceDTO] = {}
        for center in centers:
            own = bindings.get(center.id, [])
            kind = MACHINE_KINDS.get(str(center.machine_type))
            group = str(own[0].fields.get("group")) if own else None
            result[center.id] = AdemSourceDTO(
                package_version=package.version,
                published_at=package.published_at,
                bindings=[self._dto(item, package) for item in own],
                differences=differences.get(center.id, []),
                suggestions=await self._center_candidates(
                    center,
                    {(item.table_name.upper(), item.row_key) for item in own},
                    broad=False,
                ),
                form=await self._form_for(kind, group) if kind else None,
            )
        return result

    async def center_passports(self, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
        """Поля паспортов ADEM, подтверждённых за рабочими центрами."""
        bindings = await self._uow.adem_bindings.for_entities("work_center", ids)
        return {
            center_id: items[0].fields
            for center_id, items in bindings.items()
            if items and items[0].fields
        }

    async def assortment(self, material_id: int) -> AdemAssortmentDTO | None:
        material = await self._uow.materials.get(material_id)
        if material is None:
            return None
        package = await self._package()
        if package is None:
            return AdemAssortmentDTO(material_id=material_id, coverage="no_package")
        bindings = await self._uow.adem_bindings.for_entities("material", [material_id])
        marks = [
            str(item.fields.get("marka"))
            for item in bindings.get(material_id, [])
            if item.fields.get("marka")
        ]
        if not marks:
            return AdemAssortmentDTO(material_id=material_id, coverage="no_binding")
        return AdemAssortmentDTO(
            material_id=material_id,
            marks=marks,
            rows=round_assortment(await self._common()),
            coverage="ok",
        )
