"""Снимок заготовки и предварительного маршрута простого ступенчатого вала."""

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import groupby
from typing import Literal

from app.domain.dto.route import (
    PlanStepDTO,
    PlanStepGeometryDTO,
    RadialCutDTO,
    RoundStockDTO,
    RoundStockStateDTO,
    ShaftResourceSelectionDTO,
    SteppedShaftReportDTO,
)
from app.domain.engine import process_planner as planner
from app.domain.engine.feature_pipeline import detect_morphology
from app.domain.engine.geometry import RoundStock, rotation_axis_by_extents
from app.domain.engine.route_geometry import (
    bind_shaft_surfaces,
    rotate_to_z_axis,
    unique_surface_areas,
)
from app.domain.engine.route_resources import (
    CenterCapability,
    assess_operation,
    check_shared_setup,
)
from app.domain.engine.scad_metrics import MeshMeasurements
from app.domain.engine.volume_guard import VolumeBalance, compute_volume_balance

SHAFT_OPERATIONS = {
    planner.OP_SAWING,
    planner.OP_FACING,
    planner.OP_TURNING_ROUGH,
    planner.OP_TURNING_FINISH,
}


@dataclass(frozen=True)
class ShaftGeometry:
    plan: planner.ProcessPlanResult
    balance: VolumeBalance | None
    axis_rotation: Literal["x", "y"] | None
    mesh_face_count: int
    areas_mm2: tuple[float | None, ...]


@lru_cache(maxsize=16)
def analyze_stepped_shaft(
    stl_bytes: bytes,
    mesh: MeshMeasurements,
    stock: RoundStock,
    step_edits: tuple[tuple[str, int], ...] | None,
) -> ShaftGeometry | None:
    triangles = planner.parse_stl_triangles(stl_bytes)
    if not triangles:
        return None
    if mesh.inclined_rotational_axis:
        return None
    axis = mesh.rotation_axis or rotation_axis_by_extents(mesh.extents_mm)
    if axis != "z":
        triangles = rotate_to_z_axis(triangles, axis)
    try:
        plan = planner.analyze_triangles_and_build_route(
            triangles,
            v_net_mm3=mesh.volume_mm3,
            axial_cv=mesh.radial_section_cv,
            morphology=detect_morphology(
                mesh.principal_inertia, mesh.radial_section_cv
            ),
            round_stock=stock,
        )
    except ValueError:
        # В прежнем режиме расчёт допустим и для расходящихся модели и шаблона.
        return None
    finish_diameters = {
        feature.diameter_mm
        for feature in plan.features
        if feature.operation_code == planner.OP_TURNING_FINISH
    }
    if (
        plan.part_family != planner.PART_FAMILY_ROD
        or len(finish_diameters) < 2
        or any(
            feature.operation_code not in SHAFT_OPERATIONS for feature in plan.features
        )
    ):
        return None
    plan = _apply_step_order(plan, step_edits)
    plan = bind_shaft_surfaces(triangles, plan)
    return ShaftGeometry(
        plan=plan,
        balance=compute_volume_balance(triangles, plan),
        axis_rotation=None if axis == "z" else axis,
        mesh_face_count=len(triangles),
        areas_mm2=unique_surface_areas(triangles, plan.features),
    )


def _apply_step_order(
    plan: planner.ProcessPlanResult, edits: tuple[tuple[str, int], ...] | None
) -> planner.ProcessPlanResult:
    by_id = {
        (
            f"{step.operation_code}:{step.step_order}:{step.diameter_mm:g}:"
            f"{step.z_start_mm:g}:{step.z_end_mm:g}"
        ): step
        for step in plan.features
    }
    if edits is None:
        edits = tuple((step_id, step.setup_number) for step_id, step in by_id.items())
    if len(edits) != len(by_id) or {step_id for step_id, _ in edits} != by_id.keys():
        raise ValueError(
            "Маршрут изменился. Сбросьте правки и откройте редактор заново."
        )
    has_sawing = any(step.operation_code == planner.OP_SAWING for step in plan.features)
    if (has_sawing and by_id[edits[0][0]].operation_code != planner.OP_SAWING) or any(
        (setup == 0) != (by_id[step_id].operation_code == planner.OP_SAWING)
        for step_id, setup in edits
    ):
        raise ValueError("Отрезка должна идти первой, перед токарными установами.")
    setup_runs = [setup for setup, _ in groupby(number for _, number in edits)]
    if len(setup_runs) != len(set(setup_runs)):
        raise ValueError("Переходы одного установа должны идти подряд.")
    features = tuple(
        replace(
            by_id[step_id],
            feature_id=step_id,
            step_order=10 + 5 * index,
            setup_number=setup,
            title=by_id[step_id].title.removeprefix(
                f"Установ {by_id[step_id].setup_number}: "
            ),
        )
        for index, (step_id, setup) in enumerate(edits)
    )
    return replace(plan, features=features)


def _stock_state(
    stock: RoundStock, length: float, density_g_cm3: float
) -> RoundStockStateDTO:
    volume = stock.volume_mm3(length)
    return RoundStockStateDTO(
        diameter_mm=stock.diameter_mm,
        length_mm=length,
        volume_mm3=round(volume, 3),
        mass_kg=round(volume * density_g_cm3 / 1_000_000, 3),
    )


def round_stock_snapshot(stock: RoundStock, density_g_cm3: float) -> RoundStockDTO:
    return RoundStockDTO(
        variant_id=stock.variant_id,
        rule_version=1,
        purchase=_stock_state(stock, stock.purchase_length_mm, density_g_cm3),
        after_sawing=_stock_state(stock, stock.after_saw_length_mm, density_g_cm3),
        saw_kerf_mm=stock.saw_kerf_mm,
        facing_allowance_mm=stock.facing_allowance_mm,
    )


def build_shaft_report(
    geometry: ShaftGeometry,
    stock: RoundStock,
    *,
    density_g_cm3: float,
    turning_norm_code: str,
    turning_group: str,
    estimate_setup_count: int | None,
    capabilities: list[CenterCapability],
    setup_resources: dict[int, ShaftResourceSelectionDTO],
    prefer_rate: bool = False,
    material_iso_group: str | None = None,
) -> SteppedShaftReportDTO:
    plan = geometry.plan
    assert plan.stock_z_start_mm is not None
    stock_snapshot = round_stock_snapshot(stock, density_g_cm3)

    total = round(plan.removed_volume_mm3, 3)
    volumes = (
        geometry.balance.exact_volumes_mm3
        if geometry.balance is not None
        else (None,) * len(plan.features)
    )
    allocated = (
        round(math.fsum(volume for volume in volumes if volume is not None), 3)
        if geometry.balance is not None
        else None
    )
    if allocated is not None and allocated > total:
        volumes = (None,) * len(plan.features)
        allocated = None

    steps: list[PlanStepDTO] = []
    setups: dict[int, list[PlanStepDTO]] = defaultdict(list)
    for feature, volume, area in zip(
        plan.features, volumes, geometry.areas_mm2, strict=True
    ):
        assert feature.requirements is not None
        resource = assess_operation(
            feature.requirements, capabilities, material_iso_group
        )
        is_sawing = feature.operation_code == planner.OP_SAWING
        assert feature.feature_id is not None
        step = PlanStepDTO(
            step_id=feature.feature_id,
            step_order=feature.step_order,
            setup_number=feature.setup_number,
            operation_code=feature.operation_code,
            title=feature.title,
            depends_on=(steps[-1].step_id,) if steps else (),
            geometry=PlanStepGeometryDTO(
                z_start_mm=feature.z_start_mm,
                z_end_mm=feature.z_end_mm,
                diameter_mm=feature.diameter_mm,
                d_from_mm=feature.d_from_mm,
                d_to_mm=feature.d_to_mm,
                zone_segments=feature.zone_segments,
                cut_zones=[RadialCutDTO.model_validate(z) for z in feature.cut_zones],
                face_ranges=feature.face_ranges or None,
            ),
            removed_mm3=volume,
            finish_area_mm2=area,
            time_status="missing" if is_sawing else "grouped",
            norm_code=None if is_sawing else turning_norm_code,
            resources=resource,
        )
        steps.append(step)
        setups[step.setup_number].append(step)
    if setup_resources.keys() - setups.keys():
        raise ValueError("Ресурс указан для отсутствующего установа.")
    diagnostics = []
    turning_centers = {
        center.code for center in capabilities if center.group_code == turning_group
    }
    for setup, members in setups.items():
        note = _assign_setup_resource(
            members,
            setup_resources.get(setup),
            turning_centers if setup else set(),
            prefer_rate,
        )
        if note:
            diagnostics.append(note)
    turning_setup_count = len(setups.keys() - {0})
    if estimate_setup_count is not None and estimate_setup_count != turning_setup_count:
        diagnostics.append(
            f"Токарные установы в предварительном маршруте — {turning_setup_count}. "
            f"В интегральной смете — {estimate_setup_count}."
        )
    if allocated is None:
        diagnostics.append(
            "Распределение съёма по переходам недоступно для этой сетки."
        )
    return SteppedShaftReportDTO(
        stock=stock_snapshot,
        steps=steps,
        axis_rotation=geometry.axis_rotation,
        stock_center_xy=plan.stock_center_xy,
        stock_z_start_mm=plan.stock_z_start_mm,
        mesh_face_count=geometry.mesh_face_count,
        total_removed_mm3=total,
        allocated_removed_mm3=allocated,
        remaining_removed_mm3=(
            None if allocated is None else round(total - allocated, 3)
        ),
        diagnostics=diagnostics,
        route_geometry_key=shaft_geometry_key(stock, steps, plan.stock_z_start_mm),
    )


def shaft_geometry_key(
    stock: RoundStock, steps: list[PlanStepDTO], origin: float
) -> str:
    profile = [
        (
            step.operation_code,
            round(step.geometry.z_start_mm - origin, 3),
            round(step.geometry.z_end_mm - origin, 3),
            round(step.geometry.diameter_mm, 3),
            round(step.geometry.d_from_mm, 3)
            if step.geometry.d_from_mm is not None
            else None,
            round(step.geometry.d_to_mm, 3)
            if step.geometry.d_to_mm is not None
            else None,
            [
                (
                    round(zone.z_min_mm - origin, 3),
                    round(zone.z_max_mm - origin, 3),
                    round(zone.r_inner_mm, 3),
                    round(zone.r_outer_mm, 3),
                )
                for zone in step.geometry.cut_zones
            ],
        )
        for step in steps
    ]
    geometry = (
        stock.assortment_id,
        round(stock.diameter_mm, 3),
        round(stock.part_length_mm, 3),
        stock.saw_kerf_mm,
        stock.facing_allowance_mm,
        profile,
    )
    return hashlib.sha256(json.dumps(geometry).encode("utf-8")).hexdigest()


def _assign_setup_resource(
    steps: list[PlanStepDTO],
    selection: ShaftResourceSelectionDTO | None,
    preferred_centers: set[str],
    prefer_rate: bool,
) -> str | None:
    assessments = [step.resources for step in steps]
    check_shared_setup(assessments)
    candidates = (
        assessments[0].candidates
        if all(item.status == "compatible" for item in assessments)
        else []
    )
    if selection:
        candidates = [
            candidate
            for candidate in candidates
            if candidate.center_code == selection.center_code
            and candidate.workholding == selection.workholding
        ]
    if candidates:
        resource = min(
            candidates,
            key=lambda item: (
                prefer_rate
                and (
                    item.machine_rate_per_min is None or item.machine_rate_per_min <= 0
                ),
                (item.machine_rate_per_min or 0) if prefer_rate else 0,
                item.center_code not in preferred_centers,
                item.center_code,
                item.workholding,
            ),
        )
        for step in steps:
            step.assigned_resource = next(
                item
                for item in step.resources.candidates
                if item.center_code == resource.center_code
                and item.workholding == resource.workholding
            )
            step.resource_source = "manual" if selection else "automatic"
        return None
    if selection:
        setup_number = steps[0].setup_number
        setup = f"установа {setup_number}" if setup_number else "отрезки"
        return (
            f"Ресурс {selection.center_code} с закреплением «{selection.workholding}» "
            f"недоступен для всех переходов {setup}."
        )
    return None
