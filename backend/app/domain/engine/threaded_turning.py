"""Operation sequence for CAD threads on round parts with an axial passage."""

import math
from dataclasses import dataclass, replace
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from app.domain.engine import process_planner as turning
from app.domain.engine import route_geometry
from app.domain.engine.geometry import RoundStock, select_round_stock

THREAD_OPERATIONS = {"thread_internal", "thread_external", "threading"}
THREAD_NORM_REQUIRED = "Требуется норма нарезания резьбы."
# Pilot estimate from the four 0.5 mm passes of ADEM operation 010.
EXTERNAL_PILOT_PITCH_MM = 0.5
EXTERNAL_PILOT_PASSES = 4
EXTERNAL_PILOT_RPM = 500


@dataclass(frozen=True)
class CadThread:
    feature_id: str
    designation: str
    point: tuple[float, float, float] | None = None
    diameter_mm: float = 0.0
    pitch_mm: float | None = None
    length_mm: float = 0.0


@dataclass(frozen=True)
class _Section:
    z: float
    # Ordered by enclosed area. For an annular groove there are four contours.
    radius_bands: tuple[tuple[float, float], ...]


def _section(
    mesh: route_geometry._Mesh, z: float, center: tuple[float, float]
) -> _Section:
    bands = []
    for loop in mesh.section(z):
        bounds_center = (loop.max(axis=0) + loop.min(axis=0)) / 2
        radii = np.linalg.norm(loop - center, axis=1)
        small, large = (float(value) for value in np.quantile(radii, (0.05, 0.95)))
        if (
            small <= 0
            or large - small > max(0.25, 0.24 * large)
            or math.dist(bounds_center, center) > max(0.25, 0.08 * large)
        ):
            return _Section(z, ())
        bands.append((small, large))
    return _Section(z, tuple(bands))


def _thread_operation(
    thread: CadThread,
    point: tuple[float, float, float] | None,
    setup: int,
    side: Literal["internal", "external"] | None,
    span: tuple[float, float] | None = None,
) -> turning.RecognizedFeature:
    title = {
        "internal": "Нарезать внутреннюю резьбу",
        "external": "Нарезать наружную резьбу",
    }.get(side or "", "Нарезать резьбу · требуется определить установ")
    z = point[2] if point else 0.0
    return turning.RecognizedFeature(
        step_order=0,
        setup_number=setup,
        operation_code=f"thread_{side}" if side else "threading",
        title=f"{title} · {thread.designation}" if thread.designation else title,
        z_start_mm=span[0] if span else z,
        z_end_mm=span[1] if span else z,
        diameter_mm=thread.diameter_mm,
        length_mm=thread.length_mm or (round(span[1] - span[0], 2) if span else 0.0),
        volume_mm3=0,
        feature_id=thread.feature_id,
        method_review=side is None,
        method_basis="Признак резьбы SolidCraft",
        thread_designation=thread.designation or None,
        thread_pitch_mm=thread.pitch_mm,
    )


def unresolved_threads(
    threads: tuple[CadThread, ...], *, order: int = 0, setup: int = 1
) -> tuple[turning.RecognizedFeature, ...]:
    return tuple(
        replace(_thread_operation(thread, None, setup, None), step_order=order + i * 5)
        for i, thread in enumerate(threads, start=1)
    )


def _external_span(
    mesh: route_geometry._Mesh,
    sections: list[_Section],
    center: tuple[float, float],
    point_z: float,
    thread: CadThread,
) -> tuple[float, float] | None:
    pitch = thread.pitch_mm
    if not pitch or thread.diameter_mm <= 0:
        return None
    radius = thread.diameter_mm / 2

    def has_profile(section: _Section) -> bool:
        if not section.radius_bands:
            return False
        small, large = section.radius_bands[0]
        # A modeled thread has a varying radius within one transverse section.
        return abs(large - radius) <= 0.35 * pitch and large - small >= 0.15 * pitch

    if not has_profile(_section(mesh, point_z, center)):
        return None

    def bound(samples: list[_Section], limit: float) -> float:
        inside = point_z
        outside = limit - math.copysign(min(0.005, pitch / 100), limit - point_z)
        for sample in samples:
            if has_profile(sample):
                inside = sample.z
                continue
            outside = sample.z
            break
        else:
            if has_profile(_section(mesh, outside, center)):
                return limit
        while abs(outside - inside) > 0.01:
            z = (inside + outside) / 2
            if has_profile(_section(mesh, z, center)):
                inside = z
            else:
                outside = z
        return inside

    low_z, high_z = (float(value) for value in mesh.mesh.bounds[:, 2])
    low = bound(
        [section for section in reversed(sections) if section.z < point_z], low_z
    )
    high = bound([section for section in sections if section.z > point_z], high_z)
    if high - low >= pitch:
        return low, high
    return None


def _external_cut(
    mesh: route_geometry._Mesh,
    sections: list[_Section],
    center: tuple[float, float],
    thread: CadThread,
    span: tuple[float, float],
) -> tuple[float, tuple[tuple[int, int], ...]]:
    radius = thread.diameter_mm / 2
    low, high = span
    heights = [low, *(s.z for s in sections if low < s.z < high), high]
    removed_areas = []
    low_z, high_z = (float(value) for value in mesh.mesh.bounds[:, 2])
    for z in heights:
        loops = mesh.section(min(max(z, low_z + 0.001), high_z - 0.001))
        if not loops:
            return 0.0, ()
        section_area = route_geometry._loop_area(loops[0])
        removed_areas.append(max(0.0, math.pi * radius**2 - section_area))
    volume = float(np.trapezoid(removed_areas, x=heights))
    radii = np.linalg.norm(mesh.vertices[:, :, :2] - center, axis=2)
    pitch = thread.pitch_mm or 0
    mask = (
        (mesh.centers[:, 2] >= low)
        & (mesh.centers[:, 2] <= high)
        & (radii.min(axis=1) >= radius - pitch)
        & (radii.max(axis=1) <= radius + 0.35 * pitch)
    )
    return volume, route_geometry._ranges(mask)


def _radius_gap(radius: float, band: tuple[float, float]) -> float:
    return max(band[0] - radius, radius - band[1], 0.0)


def _thread_faces(
    sections: list[_Section],
    z: NDArray[np.float64],
    radii: NDArray[np.float64],
    walls: NDArray[np.bool_],
    point_z: float,
    band: tuple[float, float],
    *,
    external: bool,
    sample_step: float,
) -> NDArray[np.bool_]:
    # Keep the contiguous wall selected in CAD, including cosmetic threads on a
    # smooth wall. These bounds describe only the highlight, not the cutting length.
    inner, outer = band
    tolerance = max(0.08, (outer - inner) * 0.2)

    def matches(section: _Section) -> bool:
        candidates = section.radius_bands[:1] if external else section.radius_bands[1:]
        return any(
            abs(a - inner) <= tolerance and abs(b - outer) <= tolerance
            for a, b in candidates
        )

    low = high = point_z
    for section in reversed(sections):
        if section.z < point_z:
            if not matches(section):
                break
            low = section.z
    for section in sections:
        if section.z > point_z:
            if not matches(section):
                break
            high = section.z

    on_wall = walls & (radii.min(axis=1) >= inner - tolerance)
    on_wall &= radii.max(axis=1) <= outer + tolerance
    return on_wall & (z >= low - sample_step / 2) & (z <= high + sample_step / 2)


def plan(
    triangles: list[turning.Triangle],
    volume: float,
    axis: Literal["x", "y"] | None,
    threads: tuple[CadThread, ...],
    stock: RoundStock | None,
) -> turning.ProcessPlanResult | None:
    """Plan a two-sided turning sequence for a stepped, coaxial through bore."""
    mesh = route_geometry._Mesh(triangles)
    if not mesh.mesh.is_watertight:
        return None
    low, high = mesh.mesh.bounds
    x, y = (float(v) for v in (low + high)[:2] / 2)
    lo, hi = float(low[2]), float(high[2])
    length = hi - lo
    if length <= 0.5:
        return None
    mid = (lo + hi) / 2
    center = (x, y)
    sample_step = length / 48
    sections = [
        _section(mesh, float(z), center)
        for z in np.linspace(lo + sample_step / 2, hi - sample_step / 2, 48)
    ]
    if any(len(section.radius_bands) not in (2, 4) for section in sections):
        return None
    obstruction = mesh.mesh.ray.intersects_any(  # type: ignore[no-untyped-call]
        [[x, y, lo - 1]], [[0, 0, 1]]
    )
    if obstruction[0]:
        return None
    pilot = 2 * min(section.radius_bands[-1][1] for section in sections)
    halves = ([s for s in sections if s.z < mid], [s for s in sections if s.z >= mid])
    mouths = (halves[0][:12], halves[1][-12:])
    mouth_diameters = tuple(
        2 * max(section.radius_bands[1][1] for section in side) for side in mouths
    )
    if min(mouth_diameters) - pilot < 0.5:
        return None
    # Open from the larger entrance, then machine the opposite end after reversal.
    first = 0 if mouth_diameters[0] >= mouth_diameters[1] else 1
    z = mesh.centers[:, 2]
    xy = mesh.centers[:, :2] - center
    radii = np.linalg.norm(mesh.vertices[:, :, :2] - center, axis=2)
    radial_normal = np.sum(mesh.normals[:, :2] * xy, axis=1)
    normal_limit = 0.05 * np.linalg.norm(xy, axis=1)
    outward = radial_normal > normal_limit
    inward = radial_normal < -normal_limit
    thread_faces = np.zeros(len(triangles), dtype=np.bool_)
    thread_steps = []
    for thread in threads:
        point = route_geometry.axial_point(thread.point, axis) if thread.point else None
        side: Literal["internal", "external"] | None = None
        band = None
        if point and lo < point[2] < hi:
            bands = _section(mesh, point[2], center).radius_bands
            if len(bands) >= 2:
                radius = math.hypot(point[0] - x, point[1] - y)
                inner_band = min(bands[1:], key=lambda b: _radius_gap(radius, b))
                external = _radius_gap(radius, bands[0])
                internal = _radius_gap(radius, inner_band)
                if min(external, internal) <= 0.6 and abs(internal - external) > 0.25:
                    side = "external" if external < internal else "internal"
                    band = bands[0] if side == "external" else inner_band
        setup = (1 if int(point[2] >= mid) == first else 2) if point and side else 3
        span = (
            _external_span(mesh, sections, center, point[2], thread)
            if point and side == "external"
            else None
        )
        step = _thread_operation(thread, point, setup, side, span)
        if span is not None:
            removed, faces = _external_cut(mesh, sections, center, thread, span)
            step = replace(step, volume_mm3=removed, face_ranges=faces)
        if not step.face_ranges and point and band is not None:
            selected = _thread_faces(
                sections,
                z,
                radii,
                outward if side == "external" else inward,
                point[2],
                band,
                external=side == "external",
                sample_step=sample_step,
            )
            step = replace(step, face_ranges=route_geometry._ranges(selected))
        for face_start, face_end in step.face_ranges:
            thread_faces[face_start:face_end] = True
        thread_steps.append(step)

    finished_diameter = 2 * float(np.max(radii))
    stock = stock or select_round_stock(round(finished_diameter, 3), length)
    rows: list[turning.RecognizedFeature] = []

    def ring(start: float, end: float, inner: float, outer: float) -> turning.RadialCut:
        return turning.RadialCut(x, y, start, end, inner, outer)

    def add(
        code: str,
        title: str,
        setup: int,
        start: float,
        end: float,
        diameter: float = 0.0,
        *,
        through: bool = False,
        faces: NDArray[np.bool_] | None = None,
        zone: turning.RadialCut | None = None,
    ) -> None:
        # A thread keeps its own surface area even when it overlaps the turning setup.
        face_ranges = (
            route_geometry._ranges(faces & ~thread_faces) if faces is not None else ()
        )
        rows.append(
            turning.RecognizedFeature(
                step_order=0,
                setup_number=setup,
                operation_code=code,
                title=title,
                z_start_mm=start,
                z_end_mm=end,
                diameter_mm=diameter,
                length_mm=end - start,
                volume_mm3=0,
                feature_id=f"turn-{setup}-{code}",
                through=through,
                face_ranges=face_ranges,
                cut_zones=(zone,) if zone is not None and not face_ranges else (),
                show_cut_zone=zone is not None and not face_ranges,
            )
        )

    allowance = stock.facing_allowance_mm / 2
    stock_radius = stock.diameter_mm / 2
    stock_start = lo - allowance - stock.saw_kerf_mm
    if stock.saw_kerf_mm:
        add(
            "sawing",
            "Отрезать заготовку",
            0,
            stock_start,
            lo - allowance,
            stock.diameter_mm,
            zone=ring(stock_start, lo - allowance, 0, stock_radius),
        )
    for setup, side_index in enumerate((first, 1 - first), start=1):
        side_sections = halves[side_index]
        start, end = (lo, mid) if side_index == 0 else (mid, hi)
        face_lo, face_hi = (
            (lo - allowance, lo) if side_index == 0 else (hi, hi + allowance)
        )
        outside = 2 * max(s.radius_bands[0][1] for s in side_sections)
        bore = mouth_diameters[side_index]
        end_face = lo if side_index == 0 else hi
        in_setup = (z >= start) & (z <= end)
        face = (np.abs(z - end_face) <= 0.01) & (np.abs(mesh.normals[:, 2]) > 0.9)
        groove = [s for s in side_sections if len(s.radius_bands) == 4]
        groove_faces = np.zeros(len(triangles), dtype=np.bool_)
        if groove:
            groove_low = min(s.radius_bands[2][0] for s in groove)
            groove_high = max(s.radius_bands[1][1] for s in groove)
            groove_start = max(start, groove[0].z - sample_step / 2)
            groove_end = min(end, groove[-1].z + sample_step / 2)
            groove_faces = (
                (z >= groove_start)
                & (z <= groove_end)
                & (radii.min(axis=1) >= groove_low - 0.08)
                & (radii.max(axis=1) <= groove_high + 0.08)
            )
        outside_faces = in_setup & outward & ~groove_faces
        bore_faces = in_setup & inward & ~groove_faces
        outside_zone = ring(
            start, end, min(s.radius_bands[0][0] for s in side_sections), stock_radius
        )
        bore_zone = ring(start, end, pilot / 2, bore / 2)
        add(
            "facing",
            "Подрезать торец",
            setup,
            face_lo,
            face_hi,
            stock.diameter_mm,
            faces=face,
            zone=ring(face_lo, face_hi, 0, stock_radius),
        )
        add(
            "turning_rough",
            "Точить наружную поверхность начерно",
            setup,
            start,
            end,
            outside,
            faces=outside_faces,
            zone=outside_zone,
        )
        add(
            "turning_finish",
            "Точить наружную поверхность начисто",
            setup,
            start,
            end,
            outside,
            faces=outside_faces,
            zone=outside_zone,
        )
        if setup == 1:
            center_depth = pilot / 4
            a, b = (
                (end_face, end_face + center_depth)
                if side_index == 0
                else (end_face - center_depth, end_face)
            )
            add(
                "centering",
                "Центровать торец",
                setup,
                end_face,
                end_face,
                zone=ring(a, b, 0, center_depth),
            )
            add(
                "drilling",
                "Сверлить заготовку напроход",
                setup,
                lo,
                hi,
                pilot,
                through=True,
                zone=ring(lo, hi, 0, pilot / 2),
            )
            if bore - pilot >= 3:
                add(
                    "drilling_enlarge",
                    "Рассверлить внутреннюю полость",
                    setup,
                    start,
                    end,
                    bore,
                    zone=bore_zone,
                )
        add(
            "boring_rough",
            "Расточить внутреннюю полость начерно",
            setup,
            start,
            end,
            bore,
            faces=bore_faces,
            zone=bore_zone,
        )
        add(
            "boring_finish",
            "Расточить внутреннюю полость начисто",
            setup,
            start,
            end,
            bore,
            faces=bore_faces,
            zone=bore_zone,
        )
        if groove:
            add(
                "grooving",
                "Точить кольцевую канавку",
                setup,
                groove[0].z,
                groove[-1].z,
                2 * groove_high,
                faces=groove_faces,
                zone=ring(groove_start, groove_end, groove_low, groove_high),
            )
        rows.extend(s for s in thread_steps if s.setup_number == setup)
    rows.extend(s for s in thread_steps if s.setup_number == 3)
    stock_length = stock.purchase_length_mm
    blank_volume = stock.volume_mm3(stock_length)
    return turning.ProcessPlanResult(
        part_family=turning.PART_FAMILY_ROD,
        needs_reposition=True,
        recommended_aux_codes=("cutting", "cnc_setup", "reposition", "deburring"),
        features=tuple(
            replace(step, step_order=10 + i * 5) for i, step in enumerate(rows)
        ),
        stock_diameter_mm=stock.diameter_mm,
        stock_length_mm=stock_length,
        blank_volume_mm3=blank_volume,
        net_volume_mm3=volume,
        removed_volume_mm3=max(blank_volume - volume, 0.0),
        groove_count=sum(step.operation_code == "grooving" for step in rows),
        stock_center_xy=center,
        stock_z_start_mm=stock_start,
        mesh_face_count=len(triangles),
        diagnostics=("Последовательность по осевому профилю и признакам резьбы CAD.",),
    )
