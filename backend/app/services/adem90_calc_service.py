"""Сравнение расчётов заготовки, режимов обработки и норм времени ADEM."""

import math
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.adem90.blank import BlankRequest, round_kg, select_round_blank
from app.adem90.compare import (
    COMMON_SOURCE,
    match_material_rows,
    model_key,
    number,
    table_named,
    with_tables,
)
from app.adem90.machining import (
    MachiningDataError,
    cutting_table_names,
    longitudinal_grinding_case,
    plunge_grinding_case,
    tabular_cutting_case,
)
from app.adem90.machining_standard import standard_drilling, standard_milling
from app.adem90.manifest import MANIFEST_NAME, Manifest
from app.adem90.passports import (
    PASSPORT_SOURCE,
    PASSPORT_TABLES,
    MachinePassport,
    build_passport,
)
from app.adem90.profile_cut import profile_cut_case
from app.adem90.ref_tables import (
    COUNTERSINK_FEED_TABLE,
    DRILL_FEED_TABLE,
    GRINDING_REF_TABLES,
    LONGITUDINAL_GRINDING_REQUIRED,
    MILL_PLANE_FEED_TABLE,
    MILL_SLOT_FEED_TABLE,
    REAM_FEED_TABLE,
    RefTable,
    read_ref_table,
)
from app.adem90.time_norms import SOURCE as AUXILIARY_SOURCE
from app.adem90.time_norms import TABLES as AUXILIARY_TABLES
from app.adem90.time_norms import operation_time_case, operation_time_options
from app.adem90.turning import (
    CAST_IRON_TURNING,
    REREZ_TABL_SOURCE,
    STANDARD_OPERATION,
    PassportSeries,
    standard_turning_mode,
    table_group,
    tabular_turning_mode,
)
from app.db.models import AdemPackage, Material
from app.domain.dto.adem90 import (
    AdemBlankCaseDTO,
    AdemBlankCaseRequestDTO,
    AdemBlankResultDTO,
    AdemCuttingGroupDTO,
    AdemDifferenceDTO,
    AdemDrillingRequestDTO,
    AdemGrindingRequestDTO,
    AdemMachiningCaseDTO,
    AdemMachiningOptionsDTO,
    AdemMachiningRequestDTO,
    AdemProfileCutDTO,
    AdemProfileCutRequestDTO,
    AdemProjectBlankDTO,
    AdemProjectModeDTO,
    AdemStandardModeDTO,
    AdemTabularCorrectionDTO,
    AdemTabularModeDTO,
    AdemTimeCaseDTO,
    AdemTimeCaseRequestDTO,
    AdemTimeMachineRequestDTO,
    AdemTimeOptionsDTO,
    AdemTimeOptionsRequestDTO,
    AdemTurningCaseDTO,
    AdemTurningCaseRequestDTO,
    AdemTurningMachineDTO,
    AdemTurningMaterialDTO,
)
from app.domain.engine.geometry import select_round_stock
from app.repositories.uow import UnitOfWork
from app.services import adem90_service
from app.services.adem90_bindings_service import AdemBindingError
from app.services.adem90_service import AdemPackageError

Row = Mapping[str, Any]
Rows = Sequence[Row]

SERVICE_SOURCE = "GMD/BASE/Service.mdb"
REREZ_TABL = REREZ_TABL_SOURCE
# Плотность по умолчанию — из строки MATMAIN привязанного материала.
DEFAULT_DENSITY = Decimal("7.85")
_GRAVITY = Decimal("1000000")  # мм³ × г/см³ → кг


class AdemCalcError(AdemPackageError):
    """Данных для контрольного случая не хватает; текст безопасен для API."""


def _text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _round3(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


class AdemCalcService:
    """Контрольные случаи расчёта ADEM на опубликованной версии пакета."""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow
        self._active_package: AdemPackage | None = None
        self._tables_cache: dict[tuple[str, tuple[str, ...]], Mapping[str, Rows]] = {}
        self._ref_cache: dict[str, RefTable] | None = None

    # ---- данные пакета --------------------------------------------------

    async def _package(self) -> AdemPackage:
        if self._active_package is None:
            self._active_package = await self._uow.adem_packages.current()
            if self._active_package is None:
                raise AdemBindingError("Нет опубликованной версии пакета ADEM.")
        return self._active_package

    async def _tables(self, source: str, names: Sequence[str]) -> Mapping[str, Rows]:
        """Таблицы опубликованной версии по источнику; ключи — нижний регистр."""
        key = (source.casefold(), tuple(sorted(name.casefold() for name in names)))
        if key not in self._tables_cache:
            package = await self._package()
            tables = await self._uow.adem_tables.named(package.id, source, list(names))
            rows = await self._uow.adem_tables.dict_rows([table.id for table in tables])
            loaded = {table.name: rows.get(table.id, []) for table in tables}
            self._tables_cache[key] = with_tables(loaded)
        return self._tables_cache[key]

    async def _ref_tables(self) -> dict[str, RefTable]:
        """Нормализованные текстовые таблицы пакета (kind=table)."""
        if self._ref_cache is not None:
            return self._ref_cache
        package = await self._package()
        directory = adem90_service.package_directory(package.version)
        try:
            manifest = Manifest.model_validate_json(
                (directory / MANIFEST_NAME).read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            raise AdemCalcError(
                f"Манифест опубликованного пакета {package.version} недоступен."
            ) from exc
        if manifest.content_sha256 != package.content_sha256:
            raise AdemCalcError("Манифест отличается от опубликованной версии пакета.")
        tables = {}
        for entry in manifest.normalized:
            if entry.kind != "table":
                continue
            try:
                table = read_ref_table(directory / "normalized" / entry.file)
            except (OSError, ValueError) as exc:
                raise AdemCalcError(f"Недоступна таблица {entry.sources[0]}.") from exc
            tables[table.source] = table
        self._ref_cache = tables
        return tables

    def _ref_lines(self, tables: dict[str, RefTable], source: str) -> list[str]:
        table = tables.get(source)
        if table is None:
            raise AdemCalcError(
                f"В пакете нет нормализованной таблицы {source}."
            )
        return list(table.lines)

    async def _material_row(
        self, material_id: int | None
    ) -> tuple[Material, Row]:
        """Материал проекта и его строка MATMAIN (привязка или совпадение марки)."""
        if material_id is None:
            raise AdemCalcError(
                "Укажите материал: без него расчёт ADEM не воспроизводит "
                "механические характеристики."
            )
        material = await self._uow.materials.get(material_id)
        if material is None:
            raise AdemCalcError(f"Материал {material_id} не найден.")
        common = await self._tables(
            COMMON_SOURCE,
            ("MATMAIN", "MATMARKA", "NAMEGROUPMAT", "NAMEMATERIAL", "GOST"),
        )
        matmain = table_named(common, "MATMAIN")
        bindings = await self._uow.adem_bindings.for_entities(
            "material", [material.id]
        )
        for binding in bindings.get(material.id, []):
            if str(binding.table_name).casefold() != "matmain":
                continue
            key = number(binding.row_key)
            for row in matmain:
                if number(row.get("KOD_ID")) == key:
                    return material, row
        marka = {
            number(row.get("KOD_ID")): row.get("MATMARKA")
            for row in table_named(common, "MATMARKA")
        }
        rows = match_material_rows(matmain, marka, material.grade)
        if not rows:
            raise AdemCalcError(
                "Для материала проекта нет строки MATMAIN: создайте привязку "
                "или приведите марку к справочнику ADEM."
            )
        return material, rows[0]

    async def _machine_row(
        self, model: str | None, center_id: int | None, kind: str = "turning"
    ) -> Row:
        """Строка паспорта по модели или привязке рабочего центра."""
        table = PASSPORT_TABLES[kind]
        tables = await self._tables(PASSPORT_SOURCE, (table,))
        rows = table_named(tables, table)
        if center_id is not None:
            center = await self._uow.work_centers.get(center_id)
            if center is None:
                raise AdemCalcError(f"Рабочий центр {center_id} не найден.")
            bindings = await self._uow.adem_bindings.for_entities(
                "work_center", [center.id]
            )
            for binding in bindings.get(center.id, []):
                key = number(binding.row_key)
                for row in rows:
                    if str(binding.table_name).casefold() == table.casefold() and (
                        number(row.get("KOD_ID")) == key
                    ):
                        return row
        if model:
            wanted = model_key(model)
            for row in rows:
                if model_key(row.get("MODEL_TIP")) == wanted:
                    return row
            raise AdemCalcError(f"В таблице ADEM {table} нет станка «{model}».")
        raise AdemCalcError(
            "Укажите станок: модель (machine_model) или привязанный рабочий "
            "центр (work_center_id)."
        )

    async def machining_case(
        self, request: AdemMachiningRequestDTO
    ) -> AdemMachiningCaseDTO:
        package = await self._package()
        row = await self._machine_row(
            request.machine_model, request.work_center_id, request.kind
        )
        passport = build_passport(request.kind, row)
        try:
            if isinstance(request, AdemGrindingRequestDTO):
                ref_tables = (
                    await self._ref_tables()
                    if request.standard_conditions is not None
                    else None
                )
                grinding_case = (
                    longitudinal_grinding_case
                    if request.operation == "longitudinal"
                    else plunge_grinding_case
                )
                return grinding_case(request, passport, package.version, ref_tables)
            if request.standard_conditions is not None:
                standards = await self._ref_tables()
                if isinstance(request, AdemDrillingRequestDTO):
                    return standard_drilling(
                        request, standards, passport, package.version
                    )
                return standard_milling(request, standards, passport, package.version)
            tables = await self._tables(REREZ_TABL, cutting_table_names(request.kind))
            return tabular_cutting_case(request, tables, passport, package.version)
        except MachiningDataError as exc:
            raise AdemCalcError(str(exc)) from exc

    async def machining_options(self, kind: str) -> AdemMachiningOptionsDTO:
        package = await self._package()
        passport_table = PASSPORT_TABLES[kind]
        passports = await self._tables(PASSPORT_SOURCE, (passport_table,))
        models = {
            model
            for row in table_named(passports, passport_table)
            if (model := _text(row.get("MODEL_TIP"))) is not None
        }
        groups: list[AdemCuttingGroupDTO] = []
        standards = await self._ref_tables()
        required_tables = {
            "drilling": (DRILL_FEED_TABLE,),
            "milling": (MILL_PLANE_FEED_TABLE, MILL_SLOT_FEED_TABLE),
            "grinding": GRINDING_REF_TABLES,
        }[kind]
        if kind != "grinding":
            table, *_ = cutting_table_names(kind)
            modes = await self._tables(REREZ_TABL, (table,))
            ids = {
                int(group)
                for row in table_named(modes, table)
                if (group := number(row.get("gruppa_obr_mater"))) is not None
            }
            common = await self._tables(COMMON_SOURCE, ("NAMEGROUPMAT",))
            names = {
                number(row.get("KOD_ID")): (
                    _text(row.get("NAMEGROUPMATETALON"))
                    or _text(row.get("NAMEGROUPMAT"))
                )
                for row in table_named(common, "NAMEGROUPMAT")
            }
            groups = [
                AdemCuttingGroupDTO(
                    id=group, title=names.get(Decimal(group)) or f"Группа {group}"
                )
                for group in sorted(ids)
            ]
        return AdemMachiningOptionsDTO(
            package_version=package.version,
            models=sorted(models),
            groups=groups,
            standard_available=all(path in standards for path in required_tables),
            standard_hole_finishing_available=(
                kind == "drilling"
                and COUNTERSINK_FEED_TABLE in standards
                and REAM_FEED_TABLE in standards
            ),
            standard_longitudinal_grinding_available=(
                kind == "grinding"
                and all(path in standards for path in LONGITUDINAL_GRINDING_REQUIRED)
            ),
        )

    async def _time_data(
        self,
        request: AdemTimeMachineRequestDTO,
    ) -> tuple[AdemPackage, MachinePassport, Mapping[str, Rows]]:
        package = await self._package()
        row = await self._machine_row(
            request.machine_model, request.work_center_id, request.kind
        )
        passport = build_passport(request.kind, row)
        tables = await self._tables(AUXILIARY_SOURCE, AUXILIARY_TABLES)
        return package, passport, tables

    async def time_case(self, request: AdemTimeCaseRequestDTO) -> AdemTimeCaseDTO:
        package, passport, tables = await self._time_data(request)
        try:
            return operation_time_case(request, tables, passport, package.version)
        except MachiningDataError as exc:
            raise AdemCalcError(str(exc)) from exc

    async def time_options(
        self, request: AdemTimeOptionsRequestDTO
    ) -> AdemTimeOptionsDTO:
        package, passport, tables = await self._time_data(request)
        try:
            return operation_time_options(request, tables, passport, package.version)
        except MachiningDataError as exc:
            raise AdemCalcError(str(exc)) from exc

    async def profile_cut_case(
        self, request: AdemProfileCutRequestDTO
    ) -> AdemProfileCutDTO:
        package = await self._package()
        return profile_cut_case(request, package.version)

    # ---- контрольный случай: заготовка ----------------------------------

    async def blank_case(
        self, request: AdemBlankCaseRequestDTO
    ) -> AdemBlankCaseDTO:
        """Заготовка из круглого проката: ADEM против select_round_stock."""
        package = await self._package()
        material, matmain = await self._material_row(request.material_id)
        service = await self._tables(
            SERVICE_SOURCE,
            (
                "PripuskZagotovki",
                "PripuskZagotovkiShlif",
                "PripuskZagotovkiDlina",
                "PripuskZagotovkiDlina_el",
                "dopuskZagotovki",
            ),
        )
        ref = await self._ref_tables()
        diameters = ref.get("GMD/INI/Service/diametr_prut.txt")
        if diameters is None:
            raise AdemCalcError("В пакете нет ряда диаметров проката.")
        density = (
            request.density_g_cm3
            if request.density_g_cm3 is not None
            else number(matmain.get("RO")) or DEFAULT_DENSITY
        )
        inputs = BlankRequest(
            part_diameter_mm=request.part_diameter_mm,
            part_length_mm=request.part_length_mm,
            density_g_cm3=density,
            bar_length_mm=request.bar_length_mm,
            tip_prokat=request.tip_prokat,
            ust=request.ust,
            tip_rez=request.tip_rez,
            vid_sort=request.vid_sort,
            shlif=request.shlif,
            tip_shlif=request.tip_shlif,
        )
        result = select_round_blank(inputs, service, diameters.values())
        # Штатный расчёт проекта: тот же пруток и плотность.
        stock = select_round_stock(
            float(request.part_diameter_mm), float(request.part_length_mm)
        )
        project_pieces = (
            int(
                Decimal(str(request.bar_length_mm))
                / Decimal(str(stock.after_saw_length_mm + stock.saw_kerf_mm))
            )
            if request.bar_length_mm is not None
            else None
        )
        project_mass = (
            Decimal(str(stock.volume_mm3(stock.after_saw_length_mm)))
            * density
            / _GRAVITY
        )
        marka = _text(matmain.get("MARKA"))
        group = _text(matmain.get("GRUPPA"))
        comparison = [
            AdemDifferenceDTO(
                field="диаметр проката",
                project=f"{_round3(Decimal(str(stock.diameter_mm)))} мм",
                adem=f"{_round3(result.sorted_diameter_mm)} мм",
                note="ADEM берёт припуск из PripuskZagotovki и номинал "
                "diametr_prut.txt; проект — припуск норм и ряд ГОСТ.",
            ),
            AdemDifferenceDTO(
                field="длина заготовки",
                project=f"{_round3(Decimal(str(stock.after_saw_length_mm)))} мм "
                "после резки",
                adem=f"{_round3(result.length_mm)} мм",
                note="ADEM добавляет торцевой припуск по "
                "PripuskZagotovkiDlina_el; проект — торцовку норм.",
            ),
            AdemDifferenceDTO(
                field="ширина реза",
                project=f"{_round3(Decimal(str(stock.saw_kerf_mm)))} мм",
                adem=f"{_round3(result.cut_width_mm)} мм",
                note="Рез ADEM зависит от метода резки и диаметра "
                "(PripuskZagotovkiDlina).",
            ),
            AdemDifferenceDTO(
                field="припуск на зажим",
                project="нет",
                adem=f"{_round3(result.clamp_allowance_mm)} мм",
                note="ADEM вычитает зажим из длины прутка: при 1950 мм это "
                "16 деталей вместо 17 без резерва.",
            ),
            AdemDifferenceDTO(
                field="масса заготовки",
                project=f"{_round3(project_mass)} кг",
                adem=f"{round_kg(result.blank_mass_kg)} кг",
                note="Масса ADEM — по сортированному диаметру и длине "
                "заготовки; проект — по after-saw длине.",
            ),
        ]
        if request.bar_length_mm is not None:
            comparison.append(
                AdemDifferenceDTO(
                    field="деталей из прутка",
                    project=str(project_pieces),
                    adem=str(result.pieces_per_bar),
                    note="Деление нацело: проект без резерва на зажим, "
                    "ADEM — с зажимом.",
                )
            )
        return AdemBlankCaseDTO(
            package_version=package.version,
            density_g_cm3=density,
            material={
                "id": material.id,
                "grade": material.grade,
                "adem_marka": marka,
                "adem_group": group,
            },
            adem=AdemBlankResultDTO(
                allowance_mm=_round3(result.allowance_mm) or Decimal("0"),
                min_diameter_mm=_round3(result.min_diameter_mm) or Decimal("0"),
                sorted_diameter_mm=_round3(result.sorted_diameter_mm)
                or Decimal("0"),
                end_allowance_mm=_round3(result.end_allowance_mm)
                or Decimal("0"),
                length_mm=_round3(result.length_mm) or Decimal("0"),
                length_tolerance_mm=_round3(result.length_tolerance_mm),
                cut_width_mm=_round3(result.cut_width_mm) or Decimal("0"),
                clamp_allowance_mm=_round3(result.clamp_allowance_mm)
                or Decimal("0"),
                pieces_per_bar=result.pieces_per_bar,
                pieces_per_bar_no_clamp=result.pieces_per_bar_no_clamp,
                total_remainder_mm=_round3(result.total_remainder_mm),
                free_remainder_mm=_round3(result.free_remainder_mm),
                section_area_cm2=_round3(result.section_area_cm2)
                or Decimal("0"),
                blank_mass_kg=round_kg(result.blank_mass_kg),
                norm_with_remainder_kg=round_kg(result.norm_with_remainder_kg),
                norm_without_remainder_kg=round_kg(
                    result.norm_without_remainder_kg
                ),
                sources=dict(result.sources),
            ),
            project=AdemProjectBlankDTO(
                diameter_mm=_round3(Decimal(str(stock.diameter_mm)))
                or Decimal("0"),
                after_saw_length_mm=_round3(
                    Decimal(str(stock.after_saw_length_mm))
                )
                or Decimal("0"),
                purchase_length_mm=_round3(
                    Decimal(str(stock.purchase_length_mm))
                )
                or Decimal("0"),
                saw_kerf_mm=_round3(Decimal(str(stock.saw_kerf_mm)))
                or Decimal("0"),
                facing_allowance_mm=_round3(
                    Decimal(str(stock.facing_allowance_mm))
                )
                or Decimal("0"),
                pieces_per_bar=project_pieces,
                blank_mass_kg=_round3(project_mass),
                source="проект · geometry.select_round_stock · "
                "MACHINING_NORMS_V1",
            ),
            comparison=comparison,
        )

    # ---- контрольный случай: токарный переход ---------------------------

    async def turning_case(
        self, request: AdemTurningCaseRequestDTO
    ) -> AdemTurningCaseDTO:
        """Токарный переход: табличный и стандартный методы ADEM."""
        package = await self._package()
        material, matmain = await self._material_row(request.material_id)
        machine = await self._machine_row(
            request.machine_model, request.work_center_id
        )
        passport = build_passport("turning", machine)
        rpm_series = None
        if passport.rpm is not None:
            rpm_series = PassportSeries(
                values=passport.rpm.values, stepped=passport.rpm.stepped
            )
        feed_series = None
        feed = passport.feeds.get("longitudinal")
        if feed is not None:
            feed_series = PassportSeries(
                values=feed.values, stepped=feed.stepped
            )
        ref = await self._ref_tables()

        def lines(source: str) -> list[str]:
            return self._ref_lines(ref, source)

        # Материал: группа, прочность, обрабатываемость.
        matmain_group_id = int(number(matmain.get("GRUPPA_MAT")) or 0)
        group_name = _text(matmain.get("GRUPPA")) or ""
        strength = number(matmain.get("PROCHNOST"))
        cast_iron = CAST_IRON_TURNING.get(group_name.casefold())
        hardness = number(matmain.get("TVERDOST"))
        hardness_unit = (_text(matmain.get("EDTVERDOST")) or "").casefold()
        hardness_hb = hardness if hardness_unit in {"hb", "нв"} else None
        hardness_hrc = hardness if hardness_unit in {"hrc", "hrcэ"} else None
        if strength is None and cast_iron is None:
            raise AdemCalcError(
                "В строке MATMAIN нет предела прочности — стандартный расчёт "
                "скорости ADEM невозможен."
            )
        # Единица прочности: МПа или кгс/мм².
        unit = (_text(matmain.get("EDPROCHNOST")) or "Мпа").casefold()
        if strength is not None and unit.startswith("кгс"):
            strength = strength * Decimal("10")
        if cast_iron and request.operation.casefold() != STANDARD_OPERATION:
            raise AdemCalcError("Для чугуна выберите черновое наружное точение.")
        if cast_iron and not hardness_hb:
            raise AdemCalcError("В строке MATMAIN нужна твёрдость чугуна в HB.")
        speed_table, power_table = (
            cast_iron[:2] if cast_iron else ("rerezV1.txt", "rerezP1.txt")
        )
        feed_table = "rerezS2.txt" if cast_iron else "rerezS1.txt"
        machinability = number(matmain.get("MATKOEFOBR"))
        tabular = None
        material_group = group_match = None
        if request.method == "compare":
            tabl = await self._tables(
                REREZ_TABL,
                (
                    "rerez_turn",
                    "poprav_koef_turn_mat",
                    "poprav_koef_turn_vid_zag",
                    "poprav_koef_turn_spid",
                    "poprav_koef_turn_period_instr",
                    "poprav_koef_turn_mat_instr",
                    "poprav_koef_turn_ug_fi_instr",
                ),
            )
            tabular = tabular_turning_mode(
                operation=request.operation,
                suboperation=request.suboperation,
                diameter_mm=request.d_mm,
                tables=tabl,
                matmain_group_id=matmain_group_id,
                strength_mpa=strength,
                hardness_hb=hardness_hb,
                hardness_hrc=hardness_hrc,
                machinability=machinability,
                tool_material=request.plate_material,
                tool_life_min=request.tool_life_min,
                main_angle_deg=request.main_angle_deg,
                blank_kind=request.blank_kind,
                rigidity=request.rigidity,
                feed_series=feed_series,
                rpm_series=rpm_series,
            )
            groups = sorted(
                {
                    int(value)
                    for row in table_named(tabl, "rerez_turn")
                    if (value := number(row.get("gruppa_obr_mater"))) is not None
                }
            )
            material_group, group_match = table_group(matmain_group_id, groups)
        standard = standard_turning_mode(
            diameter_mm=request.d_mm,
            end_diameter_mm=request.d_end_mm,
            length_mm=request.length_mm,
            passes=request.passes,
            material_group=group_name,
            strength_mpa=strength,
            tool_type=request.plate_type,
            tool_material=request.plate_material,
            tool_life_min=request.tool_life_min,
            main_angle_deg=request.main_angle_deg,
            overrun_mm=request.overrun_mm,
            work_type=request.work_type,
            blank_kind=request.blank_kind,
            clamping=request.clamping,
            s_lines=lines(f"GMD/ALG/REREZ/txt/{feed_table}"),
            v_lines=lines(f"GMD/ALG/REREZ/txt/{speed_table}"),
            kiv_lines=lines("GMD/ALG/REREZ/txt/rerezV7.txt"),
            kfiv_lines=lines("GMD/ALG/REREZ/txt/rerezV8.txt"),
            p_lines=lines(f"GMD/ALG/REREZ/txt/{power_table}"),
            kfip_lines=lines("GMD/ALG/REREZ/txt/rerezP8.txt"),
            clamping_lines=lines("GMD/ALG/REREZ/txt/rerez10.txt"),
            feed_series=feed_series,
            rpm_series=rpm_series,
            power_kw=(
                passport.power_kw.value if passport.power_kw else None
            ),
            efficiency=(
                passport.efficiency.value if passport.efficiency else None
            ),
            hardness_hb=hardness_hb,
        )
        # Сравнение: что делает штатная проверка проекта без дискретных
        # рядов (route_resources.check_turning_cutting_mode).
        v_project = (
            Decimal(str(math.pi))
            * request.d_mm
            * standard.n_requested_rpm
            / Decimal("1000")
        )
        project_note = "Проект проверяет обороты по максимуму паспорта; "
        if rpm_series is not None:
            project_note += (
                f"запрошенные {standard.n_requested_rpm.quantize(Decimal('1'))} "
                f"об/мин не совпадают ни со ступенью ряда станка "
                f"{standard.n_accepted_rpm} об/мин."
            )
        else:
            project_note += "ряд оборотов в паспорте не задан."
        comparison = [
            AdemDifferenceDTO(
                field="подача",
                project=(
                    f"{_round3(standard.feed_table_mm * standard.feed_correction)}"
                    " мм/об"
                ),
                adem=f"{_round3(standard.feed_accepted_mm)} мм/об",
                note="ADEM приводит подачу к ступени ряда подач станка.",
            ),
            AdemDifferenceDTO(
                field="обороты шпинделя",
                project=(
                    f"{standard.n_requested_rpm.quantize(Decimal('1'))} об/мин "
                    "— в пределах максимума"
                ),
                adem=f"{standard.n_accepted_rpm.quantize(Decimal('1'))} об/мин",
                note="ADEM приводит обороты к дискретному ряду по "
                "CheckShpindle/FindDiskr.",
            ),
            AdemDifferenceDTO(
                field="основное время",
                project="оценка по Q/S или траектории",
                adem=f"{_round3(standard.to_min)} мин",
                note="To = (L + врезание + перебег) · i / (S · n).",
            ),
        ]
        machine_dto = AdemTurningMachineDTO(
            model=passport.model,
            source=f"ADEM · {PASSPORT_SOURCE} · OBORPTOK · "
            f"KOD_ID {passport.row_key}",
            rpm_stepped=bool(rpm_series and rpm_series.stepped),
            rpm_values=list(rpm_series.values) if rpm_series else [],
            feed_stepped=bool(feed_series and feed_series.stepped),
            feed_values=list(feed_series.values) if feed_series else [],
            power_kw=passport.power_kw.value if passport.power_kw else None,
            efficiency=(
                passport.efficiency.value if passport.efficiency else None
            ),
        )
        material_dto = AdemTurningMaterialDTO(
            marka=_text(matmain.get("MARKA")) or material.grade,
            group=group_name,
            matmain_group_id=matmain_group_id,
            strength_mpa=_round3(strength),
            hardness_hb=_round3(hardness_hb),
            machinability=_round3(machinability),
            table_group_id=material_group,
            table_group_match=group_match,
            source=f"ADEM · {COMMON_SOURCE} · MATMAIN · KOD_ID "
            f"{number(matmain.get('KOD_ID'))}",
        )
        return AdemTurningCaseDTO(
            package_version=package.version,
            material=material_dto,
            machine=machine_dto,
            tabular=(
                None
                if tabular is None
                else AdemTabularModeDTO(
                    group_id=tabular.group_id,
                    group_title=tabular.group_title,
                    row_kod_id=tabular.row_kod_id,
                    row_d_mm=_round3(tabular.row_d_mm) or Decimal("0"),
                    koeff=_round3(tabular.koeff) or Decimal("0"),
                    corrections=[
                        AdemTabularCorrectionDTO(
                            name=name,
                            value=_round3(value) or Decimal("0"),
                            source=source,
                        )
                        for name, value, source in tabular.corrections
                    ],
                    recommended_so_mm=_round3(tabular.recommended_so_mm)
                    or Decimal("0"),
                    recommended_v_m_min=_round3(tabular.recommended_v_m_min)
                    or Decimal("0"),
                    recommended_n_rpm=_round3(tabular.recommended_n_rpm)
                    or Decimal("0"),
                    accepted_so_mm=_round3(tabular.accepted_so_mm),
                    accepted_n_rpm=_round3(tabular.accepted_n_rpm),
                    accepted_v_m_min=_round3(tabular.accepted_v_m_min),
                    notes=list(tabular.notes),
                )
            ),
            standard=AdemStandardModeDTO(
                depth_mm=_round3(standard.depth_mm) or Decimal("0"),
                feed_table_mm=_round3(standard.feed_table_mm)
                or Decimal("0"),
                feed_correction=_round3(standard.feed_correction)
                or Decimal("0"),
                feed_accepted_mm=_round3(standard.feed_accepted_mm)
                or Decimal("0"),
                speed_formula=standard.speed_formula,
                cv=_round3(standard.cv) or Decimal("0"),
                xv=_round3(standard.xv) or Decimal("0"),
                yv=_round3(standard.yv) or Decimal("0"),
                mv=_round3(standard.mv) or Decimal("0"),
                kmv=_round3(standard.kmv) or Decimal("0"),
                kpv=_round3(standard.kpv) or Decimal("0"),
                kiv=_round3(standard.kiv) or Decimal("0"),
                kfiv=_round3(standard.kfiv) or Decimal("0"),
                v_calculated_m_min=_round3(standard.v_calculated_m_min),
                n_requested_rpm=_round3(standard.n_requested_rpm),
                n_accepted_rpm=_round3(standard.n_accepted_rpm)
                or Decimal("0"),
                v_accepted_m_min=_round3(standard.v_accepted_m_min),
                power_force_kgf=_round3(standard.power_force_kgf),
                power_required_kw=_round3(standard.power_required_kw),
                power_spindle_kw=_round3(standard.power_spindle_kw),
                power_ok=standard.power_ok,
                power_note=standard.power_note,
                approach_mm=_round3(standard.approach_mm) or Decimal("0"),
                overrun_mm=_round3(standard.overrun_mm) or Decimal("0"),
                path_length_mm=_round3(standard.path_length_mm)
                or Decimal("0"),
                to_min=_round3(standard.to_min),
                sources=dict(standard.sources),
            ),
            project=AdemProjectModeDTO(
                n_rpm=standard.n_requested_rpm.quantize(Decimal("1")),
                s_mm_per_rev=_round3(
                    standard.feed_table_mm * standard.feed_correction
                )
                or Decimal("0"),
                v_m_min=_round3(v_project),
                max_rpm=(
                    _round3(rpm_series.maximum) if rpm_series else None
                ),
                note=project_note,
            ),
            comparison=comparison,
        )
