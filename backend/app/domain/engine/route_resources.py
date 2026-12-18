"""Проверка паспортов станка, оснастки и инструмента для установов."""

import math
from dataclasses import dataclass, field
from decimal import Decimal

from app.domain.dto.route import (
    PlanStepDTO,
    ProcessCapability,
    ResourceAssessment,
    ResourceCandidate,
    RouteTool,
    TurningCuttingCheckDTO,
    TurningCuttingModeDTO,
)
from app.domain.dto.time_norms import TrajectoryTimingDTO
from app.domain.dto.tool_registry import ToolRegistryItemDTO
from app.domain.engine.process_planner import (
    OP_FACING,
    OP_TURNING_FINISH,
    OP_TURNING_ROUGH,
    OperationRequirements,
)
from app.domain.machining_norms import MACHINING_NORMS_V1 as NORMS

# Совпадение ширины паза с номиналом инструмента.
_SLOT_WIDTH_TOLERANCE_MM = 0.05
_SLOT_WIDTH_TOLERANCE_SHARE = 0.025


@dataclass(frozen=True)
class CenterCapability:
    code: str
    name: str
    capability: ProcessCapability
    group_code: str | None = None
    max_rpm: int | None = None
    rate_per_min: Decimal | None = None
    workspace_mm: tuple[float, float, float] | None = None
    axes: int | None = None
    max_turning_diameter_mm: float | None = None
    registry: dict[int, ToolRegistryItemDTO] = field(default_factory=dict)
    # Основание ограничения: поле карточки → источник («ADEM · OBORPTOK · 16К20»).
    sources: dict[str, str] = field(default_factory=dict)
    # Обязательные поля паспорта без значения ни в карточке, ни в ADEM.
    required_missing: tuple[str, ...] = ()


def _limit_reason(
    center: CenterCapability, fields: str | tuple[str, ...], text: str
) -> str:
    """Причина отказа с основанием: из какого паспорта взято ограничение."""
    names = (fields,) if isinstance(fields, str) else fields
    source = next(
        (center.sources[name] for name in names if center.sources.get(name)), None
    )
    return f"{text} Ограничение: {source}." if source else text


def assess_operation(
    step: OperationRequirements,
    centers: list[CenterCapability],
    material_iso_group: str | None = None,
) -> ResourceAssessment:
    matching_process = [c for c in centers if c.capability.process == step.process]
    if not matching_process:
        return ResourceAssessment(
            status="needs_data",
            reason=(
                "В НСИ нет паспорта для этой операции. "
                "Проверьте оснастку или кооперацию."
            ),
        )
    if step.process == "gear_cutting" and (
        step.gear_module_mm is None or step.gear_pressure_angle_deg is None
    ):
        return ResourceAssessment(
            status="needs_data", reason="Укажите модуль и угол профиля венца."
        )
    candidates: list[ResourceCandidate] = []
    pending = False
    reasons: set[str] = set()
    for center in matching_process:
        cap = center.capability
        if (
            step.part_diameter_mm > cap.max_part_diameter_mm
            or step.part_length_mm > cap.max_part_length_mm
        ):
            reasons.add("Размер детали превышает предел закрепления.")
            continue
        if step.process in {"turning", "boring", "face_recess"}:
            limit = center.max_turning_diameter_mm
            over_bed = "Диаметр заготовки превышает проходной диаметр станка."
            if limit is not None and step.part_diameter_mm > limit:
                reasons.add(_limit_reason(center, "max_turning_diameter_mm", over_bed))
                continue
            # Паспорт станка привязан, а проходного диаметра нет ни в карточке,
            # ни в ADEM: назначение требует данных, а не «тихого» пропуска.
            if limit is None and "max_turning_diameter_mm" in center.required_missing:
                pending = True
                reasons.add(
                    f"Паспорт станка {center.code} не заполнен: "
                    "максимальный диаметр над станиной."
                )
                continue
        if (
            step.stock_size_mm is not None
            and center.workspace_mm is not None
            and any(
                required > available
                for required, available in zip(
                    sorted(step.stock_size_mm), sorted(center.workspace_mm), strict=True
                )
            )
        ):
            reasons.add(
                _limit_reason(
                    center,
                    ("workspace_x_mm", "workspace_y_mm", "workspace_z_mm"),
                    "Заготовка выходит за пределы рабочей зоны станка.",
                )
            )
            continue
        if step.min_axes is not None and center.axes is None:
            pending = True
            reasons.add("Не подтверждено число управляемых осей станка.")
            continue
        if (
            step.min_axes is not None
            and center.axes is not None
            and center.axes < step.min_axes
        ):
            reasons.add("Станку не хватает управляемых осей для перехода.")
            continue
        if step.gear_helix_deg is not None:
            if cap.min_helix_deg is None or cap.max_helix_deg is None:
                pending = True
                reasons.add("Нет диапазона углов наклона станка.")
                continue
            if not cap.min_helix_deg <= step.gear_helix_deg <= cap.max_helix_deg:
                reasons.add("Станок не поддерживает угол или направление зубьев.")
                continue
        if not cap.tools:
            pending = True
            reasons.add("В паспорте нет инструмента.")
        tools: list[RouteTool] = []
        for tool in cap.tools:
            if material_iso_group and (
                tool.iso_groups and material_iso_group not in tool.iso_groups
            ):
                reasons.add(f"Инструмент не подходит для ISO {material_iso_group}.")
                continue
            match, reason = _match_tool(step, tool)
            if match and tool.registry_item_ids:
                match, reason = _match_registry_kit(
                    step, tool, center, material_iso_group
                )
            if match is None:
                pending = True
            if reason:
                reasons.add(reason)
            if match:
                tools.append(tool)
        if tools:
            chosen = next((tool for tool in tools if tool.registry_item_ids), tools[0])
            candidates.append(
                ResourceCandidate(
                    center_code=center.code,
                    center_name=center.name,
                    workholding=cap.workholding,
                    tools=[tool.name for tool in tools],
                    selected_tool=chosen.name,
                    tool_registry_item_ids=chosen.registry_item_ids,
                    group_code=center.group_code,
                    machine_rate_per_min=center.rate_per_min,
                    max_rpm=center.max_rpm,
                    matched_tools=tools,
                )
            )
    if candidates:
        return ResourceAssessment(status="compatible", candidates=candidates)
    return ResourceAssessment(
        status="needs_data" if pending else "incompatible",
        reason=" ".join(sorted(reasons)),
    )


def _match_registry_kit(
    step: OperationRequirements,
    tool: RouteTool,
    center: CenterCapability,
    material_iso_group: str | None,
) -> tuple[bool | None, str | None]:
    entries = [center.registry.get(item_id) for item_id in tool.registry_item_ids]
    has_cutter = False
    for entry in entries:
        if entry is None:
            return None, "Позиция комплекта отсутствует в реестре инструмента."
        if entry.blocked_reason or entry.stock_qty <= 0:
            return None, f"Позиция {entry.designation} недоступна на складе."
        if material_iso_group and (
            entry.iso_groups and material_iso_group not in entry.iso_groups
        ):
            return False, f"Позиция {entry.designation} не подходит для этого ISO."
        if entry.resource_unit == "insert_changes":
            insert_id = entry.linked_insert_id
            insert = center.registry.get(insert_id) if insert_id is not None else None
            if (
                insert is None
                or insert.id not in tool.registry_item_ids
                or not insert.cutting_tool
                or insert.resource_unit != "minutes"
            ):
                return None, f"Укажите совместимую пластину для {entry.designation}."
        if entry.resource_unit == "inspections" or (
            entry.resource_unit == "holes" and step.process != "drilling"
        ):
            return False, f"Ресурс {entry.designation} задан для другого перехода."
        has_cutter |= entry.cutting_tool
    if not has_cutter:
        return None, "Добавьте режущий инструмент в комплект."
    if step.process == "drilling":
        drills = [entry for entry in entries if entry is not None and entry.drill_type]
        if len(drills) != 1:
            return None, "Укажите одно сверло из реестра с диаметром и типом."
        drill = drills[0]
        if drill.drill_diameter_mm != step.tool_diameter_mm:
            return False, "Диаметр сверла из реестра не совпадает с отверстием."
        if step.reach_mm is not None and (
            drill.max_drill_depth_mm is None or step.reach_mm > drill.max_drill_depth_mm
        ):
            return False, "Недостаточная рабочая глубина сверла из реестра."
    if step.process == "milling":
        cutters = [entry for entry in entries if entry and entry.milling_diameter_mm]
        if len(cutters) != 1:
            return None, "Укажите одну фрезу из реестра с заданным диаметром."
        cutter = cutters[0]
        if (
            step.tool_diameter_mm is not None
            and cutter.milling_diameter_mm != step.tool_diameter_mm
        ):
            return False, "Диаметр фрезы из реестра не совпадает с нормой перехода."
        if (
            step.min_tool_diameter_mm is not None
            and cutter.milling_diameter_mm is not None
            and cutter.milling_diameter_mm < step.min_tool_diameter_mm
        ):
            return False, "Фреза из реестра меньше требуемой для торцевания."
        if (
            step.max_tool_diameter_mm is not None
            and cutter.milling_diameter_mm is not None
            and cutter.milling_diameter_mm > step.max_tool_diameter_mm
        ):
            return False, "Фреза из реестра шире паза или кармана."
        if step.reach_mm is not None and (
            cutter.max_milling_depth_mm is None
            or cutter.max_milling_depth_mm < step.reach_mm
        ):
            return False, "Уточните рабочую глубину фрезы из реестра."
    return True, None


def check_turning_cutting_mode(
    step: PlanStepDTO,
    mode: TurningCuttingModeDTO,
    trajectory: TrajectoryTimingDTO | None = None,
) -> TurningCuttingCheckDTO:
    if step.operation_code not in (OP_FACING, OP_TURNING_ROUGH, OP_TURNING_FINISH):
        return TurningCuttingCheckDTO(issues=["Режим доступен для токарных переходов."])
    resource = step.assigned_resource
    if resource is None:
        return TurningCuttingCheckDTO(
            issues=["Назначьте станок и закрепление по паспорту."]
        )

    issues: list[str] = []
    max_rpm = resource.max_rpm
    if max_rpm is None or max_rpm <= 0:
        issues.append(f"Укажите предельные обороты станка {resource.center_code}.")
    elif mode.spindle_rpm > max_rpm:
        issues.append(
            f"Обороты {mode.spindle_rpm} об/мин превышают предел "
            f"станка {resource.center_code} ({max_rpm} об/мин)."
        )

    geometry = step.geometry
    working_diameter = mode.working_diameter_mm
    calculated_speed = None
    calculated_feed = mode.feed_mm_per_rev * mode.spindle_rpm
    at_facing = step.operation_code == OP_FACING
    if working_diameter is None:
        issues.append("Укажите рабочий диаметр для сверки скорости резания и оборотов.")
    else:
        diameters = [
            diameter
            for diameter in (geometry.d_from_mm, geometry.d_to_mm)
            if diameter is not None
        ]
        lower = min(diameters, default=geometry.diameter_mm) if not at_facing else 0
        upper = max(diameters, default=geometry.diameter_mm)
        if not (lower - 0.001 <= working_diameter <= upper + 0.001):
            issues.append(
                f"Рабочий диаметр {working_diameter:g} мм вне диапазона перехода "
                f"{lower:g}–{upper:g} мм."
            )
        calculated_speed = math.pi * working_diameter * mode.spindle_rpm / 1000
        allowed_difference = max(
            float(NORMS.turning_speed_absolute_tolerance_m_min),
            float(NORMS.turning_speed_relative_tolerance) * calculated_speed,
        )
        if abs(calculated_speed - mode.cutting_speed_m_min) > allowed_difference:
            issues.append(
                f"Скорость {mode.cutting_speed_m_min:g} м/мин расходится с "
                f"πDn/1000 = {calculated_speed:.2f} м/мин."
            )
        radial_depth = (upper - lower) / 2
        if (
            not at_facing
            and radial_depth > 0
            and mode.depth_of_cut_mm > radial_depth + 0.001
        ):
            issues.append(
                f"Глубина {mode.depth_of_cut_mm:g} мм больше радиального припуска "
                f"перехода {radial_depth:g} мм."
            )

    matches = [
        tool.turning_limits
        for tool in resource.matched_tools
        if tool.name == mode.tool_name
    ]
    limits = None
    if not matches:
        issues.append(f"Инструмент «{mode.tool_name}» недоступен по паспорту перехода.")
    elif any(candidate != matches[0] for candidate in matches[1:]):
        issues.append(f"В паспорте заданы разные диапазоны для «{mode.tool_name}».")
    else:
        limits = matches[0]

    if limits is not None:
        for actual, allowed, label, unit in (
            (mode.cutting_speed_m_min, limits.cutting_speed_m_min, "Скорость", "м/мин"),
            (mode.feed_mm_per_rev, limits.feed_mm_per_rev, "Подача", "мм/об"),
            (mode.depth_of_cut_mm, limits.depth_of_cut_mm, "Глубина", "мм"),
        ):
            if allowed is None:
                continue
            if allowed.minimum is not None and actual < allowed.minimum:
                issues.append(
                    f"{label} {actual} {unit} ниже предела {allowed.minimum} {unit}."
                )
            if allowed.maximum is not None and actual > allowed.maximum:
                issues.append(
                    f"{label} {actual} {unit} выше предела {allowed.maximum} {unit}."
                )
        feed_limit = limits.feed_mm_per_rev
        if trajectory is not None and feed_limit and feed_limit.maximum is not None:
            maximum_per_min = Decimal(str(feed_limit.maximum)) * mode.spindle_rpm
            if any(
                segment.kind == "cutting" and segment.feed_mm_min > maximum_per_min
                for segment in trajectory.segments
            ):
                issues.append(
                    f"Подача CAM выше предела {maximum_per_min:g} мм/мин "
                    "при выбранных оборотах."
                )
    return TurningCuttingCheckDTO(
        max_rpm=max_rpm,
        tool_limits=limits,
        calculated_speed_m_min=round(calculated_speed, 3) if calculated_speed else None,
        calculated_feed_mm_min=round(calculated_feed, 3),
        issues=issues,
    )


def _match_tool(
    step: OperationRequirements, tool: RouteTool
) -> tuple[bool | None, str | None]:
    for actual, lower, upper, name in (
        (
            step.tool_diameter_mm,
            tool.min_diameter_mm,
            tool.max_diameter_mm,
            "диаметр инструмента или обрабатываемого отверстия",
        ),
        (
            step.first_cut_diameter_mm,
            tool.min_first_cut_diameter_mm,
            tool.max_first_cut_diameter_mm,
            "диаметр первого врезания",
        ),
    ):
        if actual is not None:
            if lower is None or upper is None:
                return None, f"Не заполнен диапазон: {name}."
            if not lower <= actual <= upper:
                return False, f"Выход за диапазон: {name}."
    if step.reach_mm is not None:
        if tool.reach_mm is None:
            return None, "Не указан рабочий вылет инструмента."
        if tool.reach_mm < step.reach_mm:
            return False, "Недостаточная рабочая длина инструмента."
    if step.min_tool_diameter_mm is not None:
        if tool.max_diameter_mm is None:
            return None, "Не заполнен максимальный диаметр инструмента."
        if tool.max_diameter_mm < step.min_tool_diameter_mm:
            return False, "Диаметр инструмента меньше требуемого для торцевания."
    if step.max_tool_diameter_mm is not None:
        if tool.min_diameter_mm is None or tool.max_diameter_mm is None:
            return None, "Не заполнен диапазон диаметров инструмента."
        if tool.max_diameter_mm > step.max_tool_diameter_mm:
            return False, "Инструмент шире паза или кармана."
    for required, actual, label in (
        (step.max_holder_diameter_mm, tool.holder_diameter_mm, "диаметр державки"),
        (step.max_corner_radius_mm, tool.corner_radius_mm, "радиус инструмента"),
    ):
        if required is None:
            continue
        if actual is None:
            return None, f"Не заполнен параметр инструмента: {label}."
        if actual > required:
            return False, f"Превышен допустимый параметр: {label}."
    # Номинал фрезы — целое число миллиметров, а паз по чертежу даётся с
    # зазором под шпонку (16,1 для шпонки 16): совпадение в пределах 2,5%.
    slot = tool.slot_width_mm
    if step.slot_width_mm is not None:
        width = step.slot_width_mm
        if tool.min_slot_width_mm is not None or tool.max_slot_width_mm is not None:
            if tool.min_slot_width_mm is None or tool.max_slot_width_mm is None:
                return None, "Не заполнен диапазон: ширина паза."
            if not tool.min_slot_width_mm <= width <= tool.max_slot_width_mm:
                return False, "Выход за диапазон: ширина паза."
        elif slot is None:
            return None, "Не заполнен параметр инструмента: ширина паза."
        elif abs(width - slot) > max(
            _SLOT_WIDTH_TOLERANCE_MM, _SLOT_WIDTH_TOLERANCE_SHARE * width
        ):
            return False, "Инструмент не соответствует параметру: ширина паза."
    for actual, available, name in (
        (step.gear_module_mm, tool.gear_module_mm, "модуль"),
        (step.gear_pressure_angle_deg, tool.gear_pressure_angle_deg, "угол профиля"),
    ):
        if actual is not None:
            if available is None:
                return None, f"Не заполнен параметр инструмента: {name}."
            if abs(actual - available) > 0.05:
                return False, f"Инструмент не соответствует параметру: {name}."
    return True, None


def check_shared_setup(steps: list[ResourceAssessment]) -> None:
    """Совместимое закрепление должно подходить всем переходам установа."""
    sets = [
        {(item.center_code, item.workholding) for item in step.candidates}
        for step in steps
    ]
    common = set.intersection(*sets) if sets else set()
    for step in steps:
        if common:
            step.candidates = [
                item
                for item in step.candidates
                if (item.center_code, item.workholding) in common
            ]
        elif step.candidates:
            step.status = "setup_review"
            step.reason = (
                "Требуется общий станок и одно закрепление для переходов установа."
            )
