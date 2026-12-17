"""Machining features on non-rotational parts, in the original mesh frame."""

import math
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import TypeAlias

import numpy as np
import trimesh
from numpy.typing import NDArray
from shapely import polygons, union_all  # type: ignore[import-untyped]
from shapely.geometry import Polygon  # type: ignore[import-untyped]

from app.domain.engine import route_geometry
from app.domain.engine.prismatic_surfaces import (
    EXTERIOR_OPERATIONS,
    FACE_MILLING,
    OPEN_MILLING,
    PROFILE_MILLING,
    REVIEW_STEP,
    SURFACE_MILLING,
    WALL_MILLING,
    exterior_passes,
)
from app.domain.engine.process_planner import (
    OP_DRILLING,
    OP_MILLING,
    PART_FAMILY_PLATE,
    CutFrame,
    ProcessPlanResult,
    ProfileCut,
    RecognizedFeature,
    Triangle,
)

Axis: TypeAlias = tuple[float, float, float]
FloatArray: TypeAlias = NDArray[np.float64]
StockBox: TypeAlias = tuple[float, float, float]
MAX_FACES = 120_000


@dataclass(frozen=True)
class _Candidate:
    feature: RecognizedFeature
    approach: Axis
    alternative: Axis | None = None


def _canonical(normal: FloatArray) -> FloatArray:
    largest = int(np.argmax(np.abs(normal)))
    return normal * (1 if normal[largest] >= 0 else -1)


def _basis(normal: FloatArray) -> FloatArray:
    u = np.eye(3)[np.argmin(np.abs(normal))]
    u -= (u @ normal) * normal
    u /= np.linalg.norm(u)
    return np.column_stack((u, np.cross(normal, u), normal))


def _axes(mesh: route_geometry._Mesh, hints: tuple[Axis, ...]) -> list[FloatArray]:
    pairs = mesh.mesh.face_adjacency
    a, b = mesh.normals[pairs[:, 0]], mesh.normals[pairs[:, 1]]
    cross = np.cross(a, b)
    magnitude = np.linalg.norm(cross, axis=1)
    # Shared edges between adjacent facets of a cylinder give its axial direction.
    curved = (magnitude > 0.008) & (np.sum(a * b, axis=1) > 0.88)
    directions = cross[curved] / magnitude[curved, None]
    major = np.argmax(np.abs(directions), axis=1)
    directions *= np.sign(directions[np.arange(len(directions)), major])[:, None]
    _, indexes, counts = np.unique(
        directions.round(2), axis=0, return_index=True, return_counts=True
    )
    facets = sorted(
        mesh.mesh.facets,
        key=lambda group: mesh.mesh.area_faces[group].sum(),
        reverse=True,
    )
    candidates = [
        *directions[indexes[np.argsort(-counts, kind="stable")[:12]]],
        *(_canonical(mesh.normals[group[0]]) for group in facets[:12]),
        *(np.asarray(direction, dtype=float) for direction in hints),
        *np.eye(3),
    ]
    axes: list[FloatArray] = []
    for candidate in candidates:
        if all(abs(candidate @ axis) < 0.9994 for axis in axes):
            axes.append(candidate)
    return axes


def _base_direction(mesh: route_geometry._Mesh, axes: list[FloatArray]) -> Axis:
    """Choose an exposed support plane using its area and stock-axis depth."""
    area = np.asarray(mesh.mesh.area_faces)
    centers = mesh.centers
    best = min(axes, key=lambda axis: np.ptp(mesh.mesh.vertices @ axis))
    best_score = 0.0
    for axis in axes:
        projected = mesh.mesh.vertices @ axis
        low, high = float(np.min(projected)), float(np.max(projected))
        if high - low <= 0.01:
            continue
        levels = centers @ axis
        alignment = mesh.normals @ axis
        for side, limit in ((1, high), (-1, low)):
            patch = (np.abs(levels - limit) < 0.06) & (side * alignment > 0.999)
            score = float(area[patch].sum()) / (high - low)
            if score > best_score + 0.01:
                best, best_score = side * axis, score
    return route_geometry._vec3(best)


def _mouths(
    mesh: route_geometry._Mesh,
    basis: FloatArray,
    center: FloatArray,
    radius: float,
    low: float,
    high: float,
) -> tuple[bool, bool]:
    # Test the center and four off-center rays. A single tangent ray can
    # escape through a crossing hole or through a tessellation edge.
    offset = radius * 0.4
    xy = center + np.array(
        [(0, 0), (offset, 0), (-offset, 0), (0, offset), (0, -offset)]
    )
    origins = np.column_stack((xy, np.full(len(xy), (low + high) / 2))) @ basis.T
    axis = basis[:, 2]
    hits = mesh.mesh.ray.intersects_first(
        np.tile(origins, (2, 1)), np.repeat([-axis, axis], len(xy), axis=0)
    )
    return bool(np.count_nonzero(hits[:5] < 0) >= 3), bool(
        np.count_nonzero(hits[5:] < 0) >= 3
    )


def _cylinders(mesh: route_geometry._Mesh, direction: FloatArray) -> list[_Candidate]:
    basis = _basis(direction)
    pairs = mesh.mesh.face_adjacency
    normals = mesh.normals
    wall = np.abs(normals @ direction) < 0.025
    a, b = pairs[:, 0], pairs[:, 1]
    nearly_parallel = np.sum(normals[a] * normals[b], axis=1) > 0.88
    edges = pairs[wall[a] & wall[b] & nearly_parallel]
    result: list[_Candidate] = []
    for component in trimesh.graph.connected_components(
        edges, min_len=12, engine="networkx"
    ):
        candidate = _cylinder(mesh, basis, component)
        if candidate is not None:
            result.append(candidate)
    return result


def _blind_floor(
    mesh: route_geometry._Mesh,
    basis: FloatArray,
    center: FloatArray,
    radius: float,
    end: float,
    sign: int,
) -> NDArray[np.int_]:
    depth = sign * (mesh.vertices @ basis[:, 2] - end)
    slopes = np.abs(mesh.normals @ basis[:, 2]) > 0.05
    candidates = np.flatnonzero(
        slopes & (depth.min(axis=1) >= -0.02) & (depth.min(axis=1) <= 0.02)
    )
    radii = np.linalg.norm(mesh.vertices[candidates] @ basis[:, :2] - center, axis=2)
    tolerance = max(0.055, radius * 0.012)
    return candidates[
        (radii.max(axis=1) <= radius + tolerance)
        & (
            (depth[candidates].max(axis=1) < 0.03)
            | (radii.min(axis=1) < radius - tolerance)
        )
    ]


def _cylinder(
    mesh: route_geometry._Mesh, basis: FloatArray, faces: NDArray[np.int_]
) -> _Candidate | None:
    if 3 * len(faces) < route_geometry._MIN_CIRCLE_POINTS:
        return None
    local = mesh.vertices[faces] @ basis
    xy = np.unique(local[:, :, :2].reshape(-1, 2).round(5), axis=0)
    circle = route_geometry._fit_circle(xy)
    if circle is None:
        return None
    center = np.array([circle.x, circle.y])
    offsets = local.mean(axis=1)[:, :2] - center
    # Exterior bosses and rounded edges do not have inward radial normals.
    dots = np.sum(offsets * (mesh.normals[faces] @ basis)[:, :2], axis=1)
    if np.count_nonzero(dots < -0.85 * circle.radius) < 0.95 * len(faces):
        return None
    angles = np.sort(np.arctan2(xy[:, 1] - circle.y, xy[:, 0] - circle.x))
    gap = float(np.diff(np.r_[angles, angles[0] + math.tau]).max())
    if gap > math.pi * 0.85:
        return None
    low, high = float(np.min(local[:, :, 2])), float(np.max(local[:, :, 2]))
    if high - low < 0.25:
        return None
    bottom, top = _mouths(mesh, basis, center, circle.radius, low, high)
    if not (top or bottom):
        return None
    floor = (
        _blind_floor(
            mesh, basis, center, circle.radius, low if top else high, -1 if top else 1
        )
        if top != bottom
        else np.array([], dtype=int)
    )
    if floor.size:
        depths = mesh.vertices[floor] @ basis[:, 2]
        low, high = min(low, float(np.min(depths))), max(high, float(np.max(depths)))
    normal = route_geometry._vec3(basis[:, 2])
    reverse = route_geometry._vec3(-basis[:, 2])
    # Use the measured perimeter and true cylinder radius for the cut frame.
    # Triangulation differences are clipped later against the actual blank.
    arc = np.linspace(0, math.tau, 128, endpoint=False)
    profile = tuple(
        (float(x), float(y))
        for x, y in center + circle.radius * np.column_stack((np.cos(arc), np.sin(arc)))
    )
    diameter = round(2 * circle.radius, 3)
    length = round(high - low, 3)
    through = bottom and top
    connected = not through and not floor.size
    name = (
        "Сквозное отверстие"
        if through
        else ("Отверстие с выходом в полость" if connected else "Глухое отверстие")
    )
    selected = np.zeros(len(mesh.vertices), dtype=bool)
    selected[faces] = True
    selected[floor] = True
    world_z = mesh.vertices[selected, :, 2]
    cut = ProfileCut(
        circle.x,
        circle.y,
        low,
        high,
        diameter,
        diameter,
        0.0,
        profile,
        CutFrame(
            (0.0, 0.0, 0.0),
            route_geometry._vec3(basis[:, 0]),
            route_geometry._vec3(basis[:, 1]),
            normal,
        ),
    )
    return _Candidate(
        RecognizedFeature(
            0,
            0,
            OP_DRILLING,
            f"{name} Ø{diameter:g} × {length:g} мм",
            float(np.min(world_z)),
            float(np.max(world_z)),
            diameter,
            length,
            math.pi * circle.radius**2 * (high - low),
            face_ranges=route_geometry._ranges(selected),
            cut_zones=(cut,),
            method_review=True,
            through=through,
            opens_into_passage=connected,
        ),
        normal if top else reverse,
        reverse if through else None,
    )


def _counterbores(holes: list[_Candidate]) -> list[_Candidate]:
    result = []
    for candidate in holes:
        outer = candidate.feature
        cut = outer.cut_zones[0]
        assert isinstance(cut, ProfileCut) and cut.frame is not None
        inner = None
        for item in holes:
            bore = item.feature
            other = bore.cut_zones[0]
            assert isinstance(other, ProfileCut) and other.frame is not None
            if (
                other.frame == cut.frame
                and outer.diameter_mm > bore.diameter_mm + 0.2
                and math.hypot(cut.x_mm - other.x_mm, cut.y_mm - other.y_mm) < 0.08
                and min(
                    abs(cut.z_min_mm - other.z_max_mm),
                    abs(cut.z_max_mm - other.z_min_mm),
                )
                < 0.12
            ):
                inner = other
                break
        if inner is None:
            result.append(candidate)
            continue
        side = 1 if cut.z_min_mm >= inner.z_max_mm - 0.12 else -1
        approach = tuple(float(side * value) for value in cut.frame.normal)
        result.append(
            _Candidate(
                replace(
                    outer,
                    operation_code="counterbore",
                    title=f"Цековка Ø{outer.diameter_mm:g} × {outer.length_mm:g} мм",
                    through=False,
                ),
                (approach[0], approach[1], approach[2]),
            )
        )
    return result


def _surface_features(mesh: route_geometry._Mesh) -> list[_Candidate]:
    empty = ProcessPlanResult(PART_FAMILY_PLATE, False, ())
    steps = route_geometry._recognize_surface_recesses(mesh, empty, set())
    result = []
    for step in steps:
        cut = step.cut_zones[0]
        assert isinstance(cut, ProfileCut) and cut.frame is not None
        # A small planar floor with walls far above it can be an external
        # transition between ribs. Treat deep non-slot recesses as review only.
        if cut.z_max_mm > 0.9 * cut.width_mm and "Паз" not in step.title:
            continue
        result.append(
            _Candidate(replace(step, length_mm=cut.z_max_mm), cut.frame.normal)
        )
    return result


def _slot_between_walls(
    mesh: route_geometry._Mesh,
    a: NDArray[np.int_],
    b: NDArray[np.int_],
) -> _Candidate | None:
    n = mesh.normals[a[0]]
    if n @ mesh.normals[b[0]] > -0.999:
        return None
    start = float(mesh.centers[a[0]] @ n)
    end = float(mesh.centers[b[0]] @ n)
    width = end - start
    if not 0.6 <= width <= 12.0:
        return None
    basis = _basis(n)
    first, second = mesh.vertices[a] @ basis, mesh.vertices[b] @ basis
    first_hull = Polygon(first[:, :, :2].reshape(-1, 2)).convex_hull
    second_hull = Polygon(second[:, :, :2].reshape(-1, 2)).convex_hull
    if first_hull.intersection(second_hull).area < 10 * width:
        return None
    first_poly = union_all(polygons(first[:, :, :2]))
    second_poly = union_all(polygons(second[:, :, :2]))
    common = first_poly.intersection(second_poly)
    if not isinstance(common, Polygon):
        return None
    if common.area < 0.55 * max(first_poly.area, second_poly.area):
        return None
    point = common.representative_point()
    origin = np.array([point.x, point.y, (start + end) / 2]) @ basis.T
    # Both wall faces must be reachable through the air gap.
    hits = mesh.mesh.ray.intersects_first([origin, origin], [n, -n])
    if hits[0] not in b or hits[1] not in a:
        return None
    outline = route_geometry._recess_outline(common)
    if outline is None or min(outline.width, outline.length) < 1.7 * width:
        return None
    u = basis[:, 0]
    v = basis[:, 1]
    t = u * math.cos(outline.angle) + v * math.sin(outline.angle)
    # A slot can open along either direction in the wall plane.
    options = [t, -t, np.cross(n, t), -np.cross(n, t)]
    wall_direction = next(
        (
            option
            for option, hit in zip(
                options,
                mesh.mesh.ray.intersects_first([origin] * 4, options),
                strict=True,
            )
            if hit < 0
        ),
        None,
    )
    if wall_direction is None:
        return None
    cut = ProfileCut(
        point.x,
        point.y,
        start,
        end,
        outline.width,
        outline.length,
        outline.angle,
        tuple((float(x), float(y)) for x, y in common.exterior.coords[:-1]),
        CutFrame(
            (0.0, 0.0, 0.0),
            route_geometry._vec3(u),
            route_geometry._vec3(v),
            route_geometry._vec3(n),
        ),
    )
    selected = np.zeros(len(mesh.vertices), dtype=bool)
    selected[a] = selected[b] = True
    z = mesh.vertices[selected, :, 2]
    step = RecognizedFeature(
        0,
        0,
        OP_MILLING,
        f"Открытый паз · ширина {width:.2f} мм",
        float(np.min(z)),
        float(np.max(z)),
        0.0,
        outline.length,
        common.area * width,
        face_ranges=route_geometry._ranges(selected),
        cut_zones=(cut,),
        method_review=True,
        tool_clearance_mm=width,
    )
    return _Candidate(step, route_geometry._vec3(wall_direction))


def _wall_slots(mesh: route_geometry._Mesh) -> list[_Candidate]:
    facets = sorted(
        mesh.mesh.facets,
        key=lambda group: mesh.mesh.area_faces[group].sum(),
        reverse=True,
    )[:45]
    result = []
    for i, a in enumerate(facets):
        for b in facets[i + 1 :]:
            slot = _slot_between_walls(mesh, a, b)
            if slot is not None:
                result.append(slot)
    return result


def _faces(feature: RecognizedFeature) -> set[int]:
    return {face for start, end in feature.face_ranges for face in range(start, end)}


def _deduplicate(candidates: list[_Candidate]) -> list[_Candidate]:
    claimed: set[int] = set()
    result = []
    for candidate in candidates:
        faces = _faces(candidate.feature)
        if len(faces & claimed) * 2 >= len(faces):
            continue
        claimed.update(faces)
        result.append(candidate)
    return result


def _direction_label(axis: Axis) -> str:
    coordinate = max(range(3), key=lambda index: abs(axis[index]))
    if abs(axis[coordinate]) > 0.998:
        sign = "+" if axis[coordinate] > 0 else "−"
        return f"Доступ со стороны {sign}{'XYZ'[coordinate]}"
    return (
        "Доступ по наклонной оси (" + ", ".join(f"{value:+.2f}" for value in axis) + ")"
    )


def _grouped_steps(
    mesh: route_geometry._Mesh, candidates: list[_Candidate], base_direction: Axis
) -> tuple[tuple[RecognizedFeature, ...], int]:
    axes = [base_direction]
    # Forced access first. A through hole can reuse an existing setup from
    # either side, and separated coaxial bores keep their individual depths.
    groups: dict[tuple[int, str, float, float, str], list[RecognizedFeature]] = (
        defaultdict(list)
    )
    for candidate in sorted(candidates, key=lambda item: item.alternative is not None):
        directions = [candidate.approach]
        if candidate.alternative is not None:
            directions.append(candidate.alternative)
        setup = next(
            (
                i
                for i, axis in enumerate(axes, 1)
                if any(np.dot(axis, direction) > 0.998 for direction in directions)
            ),
            0,
        )
        if not setup:
            axes.append(candidate.approach)
            setup = len(axes)
        feature = candidate.feature
        key = (
            setup,
            feature.operation_code,
            feature.diameter_mm,
            feature.length_mm,
            (
                feature.title
                if feature.operation_code == OP_DRILLING
                else f"{len(groups)}"
            ),
        )
        groups[key].append(feature)
    order_of = {
        FACE_MILLING: 0,
        PROFILE_MILLING: 1,
        OPEN_MILLING: 2,
        SURFACE_MILLING: 3,
        WALL_MILLING: 4,
        OP_DRILLING: 5,
        "counterbore": 6,
        OP_MILLING: 7,
    }
    steps = []
    setup_base: dict[int, str] = {}
    for index, (key, members) in enumerate(
        sorted(groups.items(), key=lambda row: (row[0][0], order_of.get(row[0][1], 7))),
        1,
    ):
        setup = key[0]
        feature = members[0]
        selected = np.zeros(len(mesh.vertices), dtype=bool)
        for member in members:
            for start, stop in member.face_ranges:
                selected[start:stop] = True
        prefix = (
            "surface-recess"
            if feature.operation_code == OP_MILLING
            else "exterior"
            if feature.operation_code in EXTERIOR_OPERATIONS
            else "prismatic"
        )
        feature_id = f"{prefix}-{index}"
        dependency = setup_base.get(setup)
        if feature.operation_code in (FACE_MILLING, PROFILE_MILLING):
            setup_base.setdefault(setup, feature_id)
        steps.append(
            replace(
                feature,
                step_order=10 * index,
                setup_number=setup,
                setup_title=_direction_label(axes[setup - 1]),
                feature_id=feature_id,
                depends_on=(dependency,) if dependency else (),
                title=(
                    f"{len(members)} × {feature.title}"
                    if len(members) > 1
                    else feature.title
                ),
                hole_count=len(members),
                volume_mm3=math.fsum(item.volume_mm3 for item in members),
                face_ranges=route_geometry._ranges(selected),
                cut_zones=tuple(cut for item in members for cut in item.cut_zones),
            )
        )
    return tuple(steps), len(axes)


def build_route(
    triangles: list[Triangle],
    volume_mm3: float,
    stock: StockBox,
    hints: tuple[Axis, ...] = (),
) -> ProcessPlanResult:
    mesh = route_geometry._Mesh(triangles)
    removed = max(0.0, math.prod(stock) - volume_mm3)
    base = (0.0, 0.0, 1.0)
    diagnostics: tuple[str, ...] = (
        "Направления доступа определены по модели. "
        "Закрепление, допуски и резьба требуют сверки с техпроцессом.",
    )
    features: tuple[RecognizedFeature, ...] = ()
    remaining_faces: tuple[tuple[int, int], ...] = ()
    setups = 1
    supported = (
        len(triangles) <= MAX_FACES
        and len(mesh.mesh.faces) == len(triangles)
        and mesh.mesh.is_watertight
    )
    if supported:
        axes = _axes(mesh, hints)
        base = _base_direction(mesh, axes)
        holes = _deduplicate(
            [
                candidate
                for direction in axes
                for candidate in _cylinders(mesh, direction)
            ]
        )
        candidates = _deduplicate(
            [*_counterbores(holes), *_wall_slots(mesh), *_surface_features(mesh)]
        )
        reserved = set().union(*(_faces(item.feature) for item in candidates))

        # A part can have its largest datum on a tall side of the stock.
        # Profile milling can use a shallower direction with less cutter reach.
        def depth(axis: FloatArray) -> float:
            return float(np.ptp(mesh.mesh.vertices @ axis))

        shallow = min(axes, key=depth)
        contour_axis = (
            route_geometry._vec3(shallow)
            if depth(np.asarray(base)) > 1.25 * depth(shallow)
            else base
        )
        exterior, remaining_faces = exterior_passes(
            mesh,
            base,
            contour_axis,
            reserved,
            stock,
            [item.approach for item in candidates],
        )
        candidates[:0] = [_Candidate(item.feature, item.direction) for item in exterior]
        features, setups = _grouped_steps(mesh, candidates, base)
    else:
        diagnostics += (
            "Детализация зон недоступна для этой сетки. Требуется проверка маршрута.",
        )
    z0, z1 = (float(value) for value in mesh.mesh.bounds[:, 2])
    review = RecognizedFeature(
        10 * (len(features) + 1),
        0 if features else 1,
        "review",
        "Оставшиеся поверхности и съём · требуется проверка",
        z0,
        z1,
        0.0,
        z1 - z0,
        removed,
        feature_id=REVIEW_STEP,
        face_ranges=remaining_faces,
        method_review=True,
    )
    return ProcessPlanResult(
        PART_FAMILY_PLATE,
        setups > 1,
        (
            ("cutting", "cnc_setup", "deburring", "reposition")
            if setups > 1
            else ("cutting", "cnc_setup", "deburring")
        ),
        features=(*features, review),
        stock_box_mm=stock,
        blank_volume_mm3=math.prod(stock),
        net_volume_mm3=volume_mm3,
        removed_volume_mm3=removed,
        mesh_face_count=len(triangles) if supported else None,
        mesh_face_limit=MAX_FACES if len(triangles) > MAX_FACES else None,
        diagnostics=diagnostics,
        residual_step_order=review.step_order,
    )
