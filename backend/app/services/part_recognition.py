import hashlib
import math
from typing import Literal
from uuid import UUID

from app.domain.dto.recognition import (
    PartRecognitionResult,
    RecognitionAccess,
    RecognitionAxis,
    RecognitionBalance,
    RecognitionFeature,
    RecognitionGeometry,
    RecognitionOperation,
    RecognitionSetup,
    RecognitionSource,
    RecognitionStock,
    StepInspection,
    Vector,
)
from app.domain.engine.feature_pipeline import MORPHOLOGY_TURNING, detect_morphology
from app.domain.engine.prismatic_surfaces import REVIEW_STEP
from app.domain.engine.process_planner import ProfileCut
from app.domain.engine.scad_metrics import MeshMeasurements
from app.domain.engine.volume_guard import assess_volume_balance
from app.services.mesh_route import (
    HOLE_MILLING,
    RecognizedFeatureDTO,
    SuggestedRouteDTO,
)
from app.services.step_import import ImportedStep

RESIDUAL_CONFIRMATION_REASON = (
    "Технологу требуется подтвердить остаток съёма по переходам."
)


def apply_residual_decision(
    recognition: PartRecognitionResult, route: SuggestedRouteDTO
) -> PartRecognitionResult:
    resolved = {RESIDUAL_CONFIRMATION_REASON}
    resolved.update(
        f"{step.title}: требуется подтвердить переход."
        for step in route.features
        if step.feature_id == REVIEW_STEP and not step.face_ranges
    )
    reasons = [
        reason for reason in recognition.review_reasons if reason not in resolved
    ]
    assert recognition.volume_balance is not None
    return recognition.model_copy(
        update={
            "review_reasons": reasons,
            "review_required": bool(reasons),
            "volume_balance": recognition.volume_balance.model_copy(
                update={"status": "technologist_confirmed"}
            ),
        }
    )


def _feature_type(step: RecognizedFeatureDTO) -> str:
    if step.recess_kind is not None:
        return step.recess_kind
    if step.operation_code in {"drilling", HOLE_MILLING}:
        return "hole_through" if step.through else "hole_blind"
    if step.operation_code in {
        "grooving",
        "face_grooving",
        "keyway_milling",
        "slot_milling",
    }:
        return "slot"
    if step.operation_code in {"pocket_milling", "open_recess_milling"}:
        return "pocket"
    return step.operation_code


def recognize_part(
    part_id: UUID,
    data: bytes,
    mesh: MeshMeasurements,
    route: SuggestedRouteDTO | None,
    *,
    scad_code: str | None = None,
    step: ImportedStep | None = None,
    plate_dimensions_mm: Vector | None = None,
) -> PartRecognitionResult:
    mesh_hash = hashlib.sha256(data).hexdigest()
    source = (
        step.source
        if step
        else RecognitionSource(
            format="scad" if scad_code is not None else "stl",
            revision_sha256=(
                hashlib.sha256(scad_code.encode("utf-8")).hexdigest()
                if scad_code is not None
                else mesh_hash
            ),
            mesh_sha256=mesh_hash,
            units_original="MM" if scad_code else "UNSPECIFIED",
            scale_to_mm=1.0,
        )
    )
    brep = step.brep if step else None
    turning = (
        brep is not None
        and brep.part_family == "turning_candidate"
        or route is not None
        and route.stock_diameter_mm is not None
        or detect_morphology(mesh.principal_inertia, mesh.radial_section_cv)
        == MORPHOLOGY_TURNING
    )
    milling = route is not None and any(
        entry.requirements is not None and entry.requirements.process == "milling"
        for entry in route.features
    )
    axis = None
    outer = (
        next((f for f in brep.features if f.type == "external_cylindrical_step"), None)
        if brep
        else None
    )
    if outer and outer.axis:
        axis = RecognitionAxis(
            origin=outer.axis_reference_mm, direction=outer.axis, confidence=1
        )
    elif turning and mesh.section_axis_xyz:
        axis = RecognitionAxis(direction=mesh.section_axis_xyz, confidence=0.8)
    exact_volume = brep.part_volume_mm3 if brep else mesh.volume_mm3
    geom = RecognitionGeometry(
        part_volume_mm3=exact_volume,
        surface_area_mm2=brep.surface_area_mm2 if brep else mesh.area_mm2,
        bbox_dimensions_mm=brep.extents_mm if brep else mesh.extents_mm,
        obb_dimensions_mm=brep.obb_dimensions_mm if brep else None,
        machining_class=(
            "unknown"
            if not mesh.valid_for_calculation
            else "turn_mill"
            if turning and milling
            else "turning"
            if turning
            else "milling"
        ),
        primary_axis=axis,
        slenderness_ratio_ld=(
            route.stock_length_mm / route.stock_diameter_mm
            if route and route.stock_diameter_mm and route.stock_length_mm
            else None
        ),
    )
    review = []
    if step and source.scale_to_mm is None:
        review.append("Исходные единицы STEP требуют проверки.")
    if step and source.healing_applied:
        review.append("Требуется подтвердить исправленную топологию STEP.")
    setup_ops: dict[int, list[RecognitionOperation]] = {}
    setup_resources: dict[int, tuple[str, str]] = {}
    features = []
    covered: set[int] = set()
    face_mapping_valid = route is not None and route.mesh_sha256 in (
        None,
        source.mesh_sha256,
    )
    if route is None or not mesh.valid_for_calculation:
        review.append("Требуется подтвердить геометрию и технологический маршрут.")
    if route is not None:
        for item in route.features:
            face_ids = (
                list(source.faces_in_ranges(item.face_ranges))
                if face_mapping_valid
                else []
            )
            covered.update(face_ids)
            code = item.feature_id or f"route:{item.step_order}"
            access = RecognitionAccess(
                min_tool_reach_mm=item.requirements.reach_mm
                if item.requirements
                else None,
                max_holder_diameter_mm=(
                    item.requirements.max_holder_diameter_mm
                    if item.requirements
                    else None
                ),
                is_accessible=(
                    False
                    if item.resources and item.resources.status == "incompatible"
                    else None
                ),
            )
            matching = (
                [
                    feature
                    for feature in brep.features
                    if feature.face_id in face_ids
                    and feature.type == "cylindrical_bore_wall"
                ]
                if brep
                else []
            )
            dimensions: dict[str, float | str | list[float] | None] = {
                "diameter_mm": item.diameter_mm or None,
                "length_mm": item.length_mm or None,
                "depth_mm": item.length_mm
                if item.operation_code in {"drilling", HOLE_MILLING}
                else None,
                "count": float(item.hole_count),
            }
            if item.thread_designation is not None:
                dimensions["thread_designation"] = item.thread_designation
            if item.thread_pitch_mm is not None:
                dimensions["thread_pitch_mm"] = item.thread_pitch_mm
            if item.recess_kind is not None:
                recess_profile = next(
                    (zone for zone in item.cut_zones if isinstance(zone, ProfileCut)),
                    None,
                )
                if recess_profile is not None:
                    dimensions.update(
                        length_mm=recess_profile.length_mm,
                        width_mm=recess_profile.width_mm,
                        depth_mm=recess_profile.z_max_mm - recess_profile.z_min_mm,
                    )
            if len(matching) == 1 and item.operation_code in {
                "drilling",
                "boring",
                HOLE_MILLING,
            }:
                bore = matching[0]
                dimensions["diameter_mm"] = bore.diameter_mm
                dimensions["depth_mm"] = bore.wall_length_mm
                access.approach_vectors = bore.entry_side_vectors
            flags = []
            if item.method_review or item.operation_code == "review":
                flags.append("method_review")
                review.append(f"{item.title}: требуется подтвердить переход.")
            if access.is_accessible is False:
                flags.append("resource_incompatible")
            features.append(
                RecognitionFeature(
                    feature_id=code,
                    type=_feature_type(item),
                    face_ids=face_ids,
                    face_ranges=item.face_ranges,
                    dimensions=dimensions,
                    accessibility=access,
                    source_confidence=0.5 if flags else 0.8,
                    data_origin=[
                        "cad_thread"
                        if code.startswith("cad-thread:")
                        else "brep_mapped_mesh"
                        if step
                        else "mesh_topology"
                    ],
                    review_flags=flags,
                )
            )
            if item.operation_code != "review":
                setup_ops.setdefault(item.setup_number, []).append(
                    RecognitionOperation(
                        op_id=f"OP-{item.step_order}",
                        sequence=item.step_order,
                        type=item.operation_code,
                        target_feature_ids=[code],
                        removed_volume_mm3=item.exact_volume_mm3,
                        method_basis=item.method_basis,
                    )
                )
            if item.assigned_resource:
                setup_resources.setdefault(
                    item.setup_number,
                    (
                        item.assigned_resource.group_code
                        or item.assigned_resource.center_code,
                        item.assigned_resource.workholding,
                    ),
                )
    stock_type: Literal["round_bar", "plate"] | None = None
    profile: dict[str, float] = {}
    stock_volume = route.blank_volume_mm3 if route else 0.0
    if plate_dimensions_mm is not None:
        stock_type = "plate"
        profile = dict(
            zip(("length", "width", "height"), plate_dimensions_mm, strict=True)
        )
        stock_volume = math.prod(plate_dimensions_mm)
    elif route and route.stock_diameter_mm and route.stock_length_mm:
        stock_type = "round_bar"
        profile = {
            "diameter": route.stock_diameter_mm,
            "length": route.stock_length_mm,
        }
    elif route and route.stock_box_mm and len(route.stock_box_mm) == 3:
        stock_type = "plate"
        profile = dict(
            zip(("length", "width", "height"), route.stock_box_mm, strict=True)
        )
    stock = (
        RecognitionStock(
            type=stock_type,
            profile_dimensions_mm=profile,
            stock_volume_mm3=stock_volume,
            total_removal_mm3=max(0.0, stock_volume - exact_volume),
        )
        if stock_type is not None and stock_volume > 0
        else None
    )
    step_inspection = None
    if brep:
        for analytic in brep.features:
            features.append(
                RecognitionFeature(
                    feature_id=f"brep:{analytic.face_id}",
                    type=analytic.type,
                    face_ids=analytic.face_ids or [analytic.face_id],
                    dimensions={
                        "diameter_mm": analytic.diameter_mm,
                        "length_mm": analytic.length_mm or analytic.wall_length_mm,
                        "width_mm": analytic.width_mm,
                        "depth_mm": analytic.depth_mm or analytic.wall_length_mm,
                    },
                    accessibility=RecognitionAccess(
                        approach_vectors=analytic.entry_side_vectors
                    ),
                    source_confidence=1,
                    data_origin=["brep_analytic"],
                )
            )
        unresolved = sorted(set(brep.unresolved_face_ids) - covered)
        step_inspection = StepInspection(
            triangle_count=max(
                (last for _, _, last in source.face_triangle_ranges), default=0
            ),
            route_triangle_limit=route.mesh_face_limit if route else None,
            initial_triangle_count=source.initial_triangle_count,
            unresolved_face_ids=unresolved,
        )
        if unresolved:
            review.append("Часть поверхностей STEP требует проверки.")
    measured = route.chip_volume_balance if route else None
    balance = None
    if measured:
        residual = measured.residual_mm3
        accounted = measured.accounted_removal_mm3
        assessment = assess_volume_balance(
            measured.exact_removed_mm3, accounted, residual
        )
        balanced = assessment.status == "within_target"
        balance = RecognitionBalance(
            initial_removal_mm3=measured.exact_removed_mm3,
            accounted_removal_mm3=accounted,
            unaccounted_residual_mm3=residual,
            residual_ratio_pct=assessment.residual_ratio_pct,
            status=(
                "balanced"
                if balanced
                else "unmeasured"
                if assessment.status == "unmeasured"
                else "review_required"
            ),
        )
        if assessment.status == "unmeasured":
            review.append("Баланс съёма по переходам требует проверки.")
        elif assessment.status == "inconsistent":
            review.append("Распределённый съём и остаток не сходятся с булевым съёмом.")
        elif assessment.status == "technologist_confirmation_required":
            review.append(RESIDUAL_CONFIRMATION_REASON)
        elif not balanced:
            review.append("Требуется распределить остаток съёма по переходам.")
    elif stock:
        balance = RecognitionBalance(
            initial_removal_mm3=stock.total_removal_mm3, status="unmeasured"
        )
        review.append("Баланс съёма по переходам требует проверки.")
    return PartRecognitionResult(
        part_id=part_id,
        source=source,
        geometry_summary=geom,
        stock=stock,
        features=features,
        setups=[
            RecognitionSetup(
                setup_id=f"S-{number:02d}",
                operations=operations,
                machine_type=setup_resources[number][0]
                if number in setup_resources
                else None,
                workholding=setup_resources[number][1]
                if number in setup_resources
                else None,
                spindle_axis=axis.direction if axis else None,
            )
            for number, operations in sorted(setup_ops.items())
        ],
        volume_balance=balance,
        step_inspection=step_inspection,
        review_required=bool(review),
        review_reasons=list(dict.fromkeys(review)),
    )
