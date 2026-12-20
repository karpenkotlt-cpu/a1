"""Compare the second turning setup with internal ADEM control data."""

import hashlib
import math

from app.domain.dto.adem90_cldata import AdemClDataDTO
from app.domain.dto.quote import QuoteRecalculationDTO
from app.domain.engine import route_geometry
from app.domain.engine.costing import finish_pass_multiplier
from app.domain.engine.process_planner import Triangle, _tri_area, parse_stl_triangles
from app.domain.engine.threaded_turning import EXTERNAL_PILOT_PASSES
from app.services.mesh_route import RecognizedFeatureDTO, SuggestedRouteDTO
from app.services.pricing_snapshot import ModelPricingSnapshot, PricingSnapshot

SECOND_SETUP = (
    ("facing", "подрезать торец"),
    ("turning_rough", "точить наружную поверхность начерно"),
    ("turning_finish", "точить наружную поверхность начисто"),
    ("boring_rough", "расточить внутреннюю полость начерно"),
    ("boring_finish", "расточить внутреннюю полость начисто"),
    ("grooving", "точить канавку"),
    ("thread_external", "нарезать наружную резьбу"),
)


def _surface(triangles: list[Triangle], step: RecognizedFeatureDTO) -> float | None:
    if not step.face_ranges:
        return None
    if any(not 0 <= start < end <= len(triangles) for start, end in step.face_ranges):
        raise ValueError(f"Грани перехода {step.feature_id} выходят за пределы STL.")
    faces = {i for start, end in step.face_ranges for i in range(start, end)}
    return math.fsum(_tri_area(triangles[i][1]) for i in faces)


def _section_volumes(
    mesh: route_geometry._Mesh,
    start: float,
    end: float,
    stock_area: float,
    pilot_area: float,
    thread: RecognizedFeatureDTO,
) -> tuple[float, float, float]:
    # Midpoint quadrature over the model's setup range. Amounts describe
    # the proposed stock split, with no inferred allowance for individual passes.
    dz = (end - start) / 96
    if dz <= 0:
        raise ValueError("Для второго установа требуется продольный диапазон.")
    outside = bore = groove = 0.0
    for i in range(96):
        z = start + (i + 0.5) * dz
        areas = [route_geometry._loop_area(loop) for loop in mesh.section(z)]
        if len(areas) in (3, 5) and areas[-1] < pilot_area / 100:
            # The end of a helical groove can leave a small detached loop in
            # one section. It is not a concentric wall of the through bore.
            areas.pop()
        if len(areas) not in (2, 4):
            raise ValueError("Осевое сечение не соответствует ступенчатой полости.")
        outer_area = areas[0]
        if thread.volume_mm3 > 0 and thread.z_start_mm <= z <= thread.z_end_mm:
            outer_area = max(outer_area, math.pi * (thread.diameter_mm / 2) ** 2)
        if outer_area > stock_area * 1.001:
            raise ValueError("Наружный контур выходит за пределы заготовки.")
        outside += max(stock_area - outer_area, 0) * dz
        bore += max(areas[-1] - pilot_area, 0) * dz
        if len(areas) == 4:
            groove += (areas[1] - areas[2]) * dz
    return outside, bore, groove


def compare_second_setup(
    calculation: QuoteRecalculationDTO, stl: bytes, reference: AdemClDataDTO
) -> dict[str, object]:
    """Estimate cutting time by step for calibration outside the price calculation."""
    result = calculation.result
    if result.report is None or result.report.mesh_route is None:
        raise ValueError("Для сверки нужен перерасчёт с токарным маршрутом.")
    route = SuggestedRouteDTO.model_validate(result.report.mesh_route)
    if route.mesh_sha256 != hashlib.sha256(stl).hexdigest():
        raise ValueError("Сетка не совпадает с сеткой перерасчёта.")
    pricing = PricingSnapshot.model_validate(
        (result.rates_snapshot or {}).get("replay")
    )
    if not isinstance(pricing.pricing, ModelPricingSnapshot):
        raise ValueError("Для сверки нужен расчёт по модели.")
    snapshot = pricing.pricing
    stock = snapshot.model.stock.round_stock
    if (
        stock is None
        or stock.diameter_mm != route.stock_diameter_mm
        or stock.purchase_length_mm != route.stock_length_mm
    ):
        raise ValueError("Для сверки нужна круглая заготовка из маршрута.")
    steps = [step for step in route.features if step.setup_number == 2]
    if [step.operation_code for step in steps] != [code for code, _ in SECOND_SETUP]:
        raise ValueError("Нужны семь переходов второго токарного установа.")
    facing, rough, finish, _, bore_finish, _, thread = steps
    pilot = next(
        (
            s
            for s in route.features
            if s.setup_number == 1 and s.operation_code == "drilling" and s.through
        ),
        None,
    )
    if pilot is None or pilot.diameter_mm <= 0:
        raise ValueError("В маршруте требуется сквозное сверление первого установа.")

    comparison = reference.comparison
    if (
        not reference.complete
        or comparison is None
        or comparison.unmatched_objects
        or comparison.unmatched_xml_positions
        or len(comparison.steps) != len(steps)
    ):
        raise ValueError("Нужна полная CLDATA, сверенная с переходами XML.")
    ref_groups = [
        [step for step in reference.steps if step.object_index == row.object_index]
        for row in comparison.steps
    ]
    for (code, description), group in zip(SECOND_SETUP, ref_groups, strict=True):
        names = {
            " ".join((r.description or "").casefold().split())
            .replace("внешнюю", "наружную")
            .replace("кольцевую канавку", "канавку")
            for r in group
        }
        if description not in names:
            raise ValueError(
                f"Последовательность CLDATA расходится с переходом {code}."
            )

    triangles = parse_stl_triangles(stl)
    if not triangles or len(triangles) != route.mesh_face_count:
        raise ValueError("Число граней не совпадает с числом граней маршрута.")
    if route.axis_rotation:
        triangles = route_geometry.rotate_to_z_axis(triangles, route.axis_rotation)
    mesh = route_geometry._Mesh(triangles)
    stock_area = math.pi * (stock.diameter_mm / 2) ** 2
    pilot_area = math.pi * (pilot.diameter_mm / 2) ** 2
    outside, bore, groove = _section_volumes(
        mesh, rough.z_start_mm, rough.z_end_mm, stock_area, pilot_area, thread
    )
    volume = (
        (stock_area - pilot_area) * facing.length_mm,
        outside,
        None,
        bore,
        None,
        groove,
        None,
    )
    surface = (
        None,
        None,
        _surface(triangles, finish),
        None,
        _surface(triangles, bore_finish),
        None,
        None,
    )

    rates = snapshot.rates
    material = calculation.request.material
    q = rates.main.q_rough_cm3_min * float(material.k_mach_rough)
    s = rates.main.s_finish_dm2_min * float(material.k_mach_finish)
    inner = rates.inner or rates.main
    inner_q = inner.q_rough_cm3_min * float(material.k_mach_rough)
    inner_s = inner.s_finish_dm2_min * float(material.k_mach_finish)
    if not all(math.isfinite(x) and x > 0 for x in (q, s, inner_q, inner_s)):
        raise ValueError("Для сверки нужны положительные производительности точения.")
    finish_factor = rates.kit_multiplier * finish_pass_multiplier(
        calculation.request.surface_roughness_ra, rates.finish_ra_multiplier
    )
    thread_time = next(
        (
            line.minutes
            for operation in result.operations
            if thread.feature_id and operation.route_step_ids == [thread.feature_id]
            for line in operation.time_lines or ()
            if line.phase == "cutting"
            and line.time_source
            and line.time_source.kind == "rule_estimate"
        ),
        None,
    )

    def rough_minutes(removed_mm3: float, rate: float) -> float | None:
        return removed_mm3 / (1000 * rate) if removed_mm3 > 0 else None

    estimates = (
        rough_minutes(volume[0], q),
        rough_minutes(outside, q),
        None if surface[2] is None else surface[2] * finish_factor / (10000 * s),
        rough_minutes(bore, inner_q),
        None if surface[4] is None else surface[4] * finish_factor / (10000 * inner_s),
        rough_minutes(groove, q),
        thread_time,
    )
    sources = (
        rates.main.code,
        rates.main.code,
        rates.main.code,
        inner.code,
        inner.code,
        rates.main.code,
        "rule_estimate",
    )
    rows = [
        {
            "step_id": step.feature_id,
            "operation_code": step.operation_code,
            "title": step.title,
            "adem_object_index": ref.object_index,
            "adem_xml_min": ref.xml_cutting_min,
            "adem_feed_min": ref.trajectory_feed_min,
            "adem_machine_min": math.fsum(r.time.machine_min for r in group),
            "model_cutting_min": minutes,
            "model_removed_mm3": removed,
            "model_finish_area_mm2": area,
            "model_norm_source": source if minutes is not None else None,
        }
        for step, ref, group, minutes, removed, area, source in zip(
            steps,
            comparison.steps,
            ref_groups,
            estimates,
            volume,
            surface,
            sources,
            strict=True,
        )
    ]
    return {
        "operation_number": reference.operation_number,
        "setup_number": 2,
        "status": "diagnostic",
        "stock_diameter_mm": stock.diameter_mm,
        "stock_length_mm": stock.purchase_length_mm,
        "stock_after_saw_length_mm": stock.after_saw_length_mm,
        "nsi_revision": (result.rates_snapshot or {}).get("nsi_revision"),
        "model_mesh_sha256": route.mesh_sha256,
        "xml_sha256": comparison.xml_sha256,
        "cldata_sha256": reference.sha256,
        "model_effective_rates": {
            "outer_q_cm3_min": q,
            "outer_s_dm2_min": s,
            "inner_q_cm3_min": inner_q,
            "inner_s_dm2_min": inner_s,
            "finish_factor": finish_factor,
        },
        "steps": rows,
        "thread": {
            "adem_travel_mm": math.fsum(
                r.time.thread_travel_mm for r in ref_groups[-1]
            ),
            "adem_pass_count": sum(r.time.thread_pass_count for r in ref_groups[-1]),
            "model_length_mm": thread.length_mm,
            "model_pitch_mm": thread.thread_pitch_mm,
            "model_pass_count": EXTERNAL_PILOT_PASSES
            if thread_time is not None
            else None,
            "model_travel_mm": thread.length_mm * EXTERNAL_PILOT_PASSES
            if thread_time is not None
            else None,
        },
    }
