"""Геометрические признаки осевых деталей по сечениям исходной STL-сетки."""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any, Literal

import numpy as np
import trimesh
from numpy.typing import NDArray
from shapely import contains_xy, distance, points, polygons, union_all  # type: ignore[import-untyped]
from shapely.errors import GEOSException  # type: ignore[import-untyped]
from shapely.geometry import LineString, Point, Polygon  # type: ignore[import-untyped]

from app.domain.engine.geometry import rotation_axis_by_extents
from app.domain.engine.process_planner import (
    OP_DRILLING,
    OP_FACING,
    OP_MILLING,
    OP_TURNING_FINISH,
    PART_FAMILY_PLATE,
    PART_FAMILY_ROD,
    CutFrame,
    OperationRequirements,
    ProcessPlanResult,
    ProfileCut,
    RadialCut,
    RecognizedFeature,
    Triangle,
    _tri_area,
    parse_stl_triangles,
)

FloatArray = NDArray[np.float64]
FaceRanges = tuple[tuple[int, int], ...]


def aligned_triangles(
    stl: bytes,
    extents: tuple[float, float, float],
    preferred_axis: Literal["x", "y", "z"] | None = None,
) -> tuple[list[Triangle], Literal["x", "y"] | None]:
    axis = preferred_axis or rotation_axis_by_extents(extents)
    triangles = parse_stl_triangles(stl)
    return (
        (triangles, None) if axis == "z" else (rotate_to_z_axis(triangles, axis), axis)
    )


def unique_surface_areas(
    triangles: list[Triangle], features: tuple[RecognizedFeature, ...]
) -> tuple[float | None, ...]:
    if not triangles:
        return (None,) * len(features)
    claimed: set[int] = set()
    result: list[float | None] = []
    for step in features:
        faces = {face for start, end in step.face_ranges for face in range(start, end)}
        result.append(
            math.fsum(_tri_area(triangles[face][1]) for face in faces - claimed)
            if faces
            else None
        )
        claimed.update(faces)
    return tuple(result)


def face_signature(triangles: list[Triangle], ranges: FaceRanges) -> str | None:
    faces = [triangles[i][1] for start, end in ranges for i in range(start, end)]
    if not faces:
        return None
    # Координаты граней с точностью 0,1 мкм. Порядок граней и вершин
    # может поменяться при записи STL, поэтому сортируем оба уровня.
    vertices = np.rint(np.asarray(faces, dtype=np.float64) * 10_000).astype("<i8")
    order = np.lexsort((vertices[:, :, 2], vertices[:, :, 1], vertices[:, :, 0]))
    canonical = vertices[np.arange(len(vertices))[:, None], order].reshape(-1, 9)
    return hashlib.sha256(
        canonical[np.lexsort(canonical.T[::-1])].tobytes()
    ).hexdigest()


@dataclass(frozen=True)
class Circle:
    x: float
    y: float
    radius: float


@dataclass(frozen=True)
class Hole:
    circle: Circle
    z_min: float
    z_max: float
    faces: FaceRanges


@dataclass(frozen=True)
class Keyway:
    width: float
    radius: float
    angle_rad: float
    faces: FaceRanges


@dataclass(frozen=True)
class Gear:
    teeth: int
    helix_deg: float
    tip_radius: float
    root_radius: float
    z_min: float
    z_max: float
    faces: FaceRanges


@dataclass(frozen=True)
class Recess:
    side: int
    inner_radius: float
    outer_radius: float
    bottom_z: float
    mouth_z: float
    faces: FaceRanges


@dataclass(frozen=True)
class AxialGeometry:
    x: float
    y: float
    z_min: float
    z_max: float
    radius: float
    bore: Hole | None
    holes: tuple[Hole, ...]
    keyway: Keyway | None
    gear: Gear | None
    recesses: tuple[Recess, ...]
    face_count: int


def _ranges(mask: NDArray[np.bool_]) -> FaceRanges:
    # Полуоткрытые интервалы в порядке исходных граней STL.
    edges = np.flatnonzero(np.diff(mask, prepend=False, append=False))
    return tuple((int(start), int(end)) for start, end in edges.reshape(-1, 2))


_MIN_CIRCLE_POINTS = 12


def _fit_circle(points: FloatArray) -> Circle | None:
    if len(points) < _MIN_CIRCLE_POINTS:
        return None
    center = points.mean(axis=0)
    xy = points - center
    squared = np.sum(xy * xy, axis=1)
    x, y, _ = np.linalg.lstsq(
        np.column_stack((2 * xy, np.ones(len(xy)))), squared, rcond=None
    )[0]
    radii = np.linalg.norm(xy - (x, y), axis=1)
    r = float(np.median(radii))
    if r < 0.5 or np.max(np.abs(radii - r)) > max(0.065, r * 0.007):
        return None
    return Circle(float(x + center[0]), float(y + center[1]), r)


def _loop_area(loop: FloatArray) -> float:
    xy = loop - loop[0]
    return (
        abs(
            float(
                np.sum(
                    xy[:, 0] * np.roll(xy[:, 1], -1) - xy[:, 1] * np.roll(xy[:, 0], -1)
                )
            )
        )
        / 2
    )


def _spectrum(loop: FloatArray, x: float, y: float) -> tuple[FloatArray, Any]:
    xy = loop - (x, y)
    radii = np.linalg.norm(xy, axis=1)
    angles = np.arctan2(xy[:, 1], xy[:, 0])
    samples = np.linspace(0, 2 * np.pi, 2048, endpoint=False)
    radial = np.interp(samples, angles, radii, period=2 * np.pi)
    return radial, np.fft.rfft(radial - radial.mean())


class _Mesh:
    def __init__(
        self, triangles: list[Triangle], basis: FloatArray | None = None
    ) -> None:
        self.vertices = np.array([verts for _, verts in triangles], dtype=np.float64)
        self.normals = np.asarray([normal for normal, _ in triangles], dtype=np.float64)
        if basis is not None:
            self.vertices = self.vertices @ basis
            self.normals = self.normals @ basis
        self.centers = self.vertices.mean(axis=1)
        # Некоторые ASCII-экспортёры заполняют нормали нулями.
        missing = np.linalg.norm(self.normals, axis=1) < 0.1
        points = self.vertices[missing]
        normals = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
        lengths = np.maximum(np.linalg.norm(normals, axis=1), 1e-12)
        self.normals[missing] = normals / lengths[:, None]
        self.mesh = trimesh.Trimesh(
            vertices=self.vertices.reshape(-1, 3),
            faces=np.arange(self.vertices.size // 3).reshape(-1, 3),
            process=True,
        )
        self.wall = np.abs(self.normals[:, 2]) < 0.25

    def section(self, z: float) -> list[FloatArray]:
        section = self.mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
        if section is None:
            return []
        loops = [loop[:-1, :2] for loop in section.discrete if len(loop) >= 5]
        return sorted(loops, key=_loop_area, reverse=True)

    def hole(self, circle: Circle) -> Hole | None:
        dx = self.vertices[:, :, :2] - (circle.x, circle.y)
        vertex_r = np.linalg.norm(dx, axis=2)
        tolerance = max(0.09, circle.radius * 0.011)
        offset = self.centers[:, :2] - (circle.x, circle.y)
        inward = np.sum(offset * self.normals[:, :2], axis=1) < -0.8 * circle.radius
        mask = np.max(np.abs(vertex_r - circle.radius), axis=1) < tolerance
        mask &= inward & self.wall
        if np.count_nonzero(mask) < 12:
            return None
        z = self.vertices[mask, :, 2]
        lo, hi = float(np.min(z)), float(np.max(z))
        # У глухого отверстия сетка содержит дно внутри окружности.
        at_end = (np.abs(self.centers[:, 2] - lo) < 0.15) | (
            np.abs(self.centers[:, 2] - hi) < 0.15
        )
        cap = (np.linalg.norm(offset, axis=1) < circle.radius * 0.8) & (
            np.max(vertex_r, axis=1) <= circle.radius + tolerance
        )
        if hi - lo < 0.5 or np.any(at_end & cap & (np.abs(self.normals[:, 2]) > 0.9)):
            return None
        return Hole(circle, lo, hi, _ranges(mask))

    def gear(
        self, profile: FloatArray, adjacent: FloatArray, x: float, y: float, dz: float
    ) -> Gear | None:
        radial, spectrum = _spectrum(profile, x, y)
        radial_next, spectrum_next = _spectrum(adjacent, x, y)
        teeth = int(np.argmax(np.abs(spectrum[12:257]))) + 12
        amplitude = 2 * abs(spectrum[teeth]) / len(radial)
        floor = max(0.08, float(np.median(radial)) * 0.0015)
        next_teeth = int(np.argmax(np.abs(spectrum_next[12:257]))) + 12
        facet_sag = float(max(radial)) * (1 - math.cos(math.pi / teeth))
        if amplitude < floor or next_teeth != teeth or np.ptp(radial) < 2.3 * facet_sag:
            return None
        if np.ptp(radial) > 0.24 * np.mean(radial) or np.ptp(radial_next) < floor:
            return None
        # Изменение фазы периодического профиля между двумя близкими сечениями.
        dphi = -np.angle(spectrum_next[teeth] / spectrum[teeth]) / teeth
        tip, root = float(max(radial)), float(min(radial))
        helix = math.degrees(math.atan(float(dphi) * (tip + root) / (2 * dz)))
        xy = self.vertices[:, :, :2] - (x, y)
        face_r = np.linalg.norm(xy, axis=2)
        mask = (
            (face_r.min(axis=1) >= root - 0.25)
            & (face_r.max(axis=1) <= tip + 0.6)
            & (np.abs(self.normals[:, 2]) < 0.92)
        )
        if not np.any(mask):
            return None
        z = self.vertices[mask, :, 2]
        return Gear(
            teeth,
            helix,
            tip,
            root,
            float(np.min(z)),
            float(np.max(z)),
            _ranges(mask),
        )

    def recess(
        self,
        loops: list[FloatArray],
        x: float,
        y: float,
        z_mid: float,
        side: int,
        bore_radius: float,
        outer_radius: float,
        rim_z: float | None,
    ) -> Recess | None:
        radii = sorted(
            circle.radius
            for loop in loops[1:]
            if (circle := _fit_circle(loop)) is not None
            and math.hypot(circle.x - x, circle.y - y) < 0.15
            and bore_radius + 1 < circle.radius < outer_radius - 1
        )
        if len(radii) < 2 or radii[-1] - radii[-2] < 2:
            return None
        inner, outer = radii[-2:]
        xy = self.centers[:, :2] - (x, y)
        r = np.linalg.norm(xy, axis=1)
        z = self.centers[:, 2]
        nz = self.normals[:, 2]
        floor = (
            (side * nz > 0.95)
            & (side * (z - z_mid) >= 0)
            & (np.abs(r - (inner + outer) / 2) < (outer - inner) * 0.25)
        )
        wall = (np.abs(r - outer) < 0.2) & self.wall & (side * (z - z_mid) > 0)
        wall &= np.sum(xy * self.normals[:, :2], axis=1) < -0.75 * outer
        if not np.any(floor) or not np.any(wall):
            return None
        bottom = float(z[floor][np.argmin(side * (z[floor] - z_mid))])
        mouth = side * float(np.max(side * self.vertices[wall, :, 2]))
        if rim_z is not None and 0 <= side * (rim_z - mouth) <= 4:
            mouth = rim_z
        if side * (mouth - bottom) < 1:
            return None
        mask = (
            (r >= inner - 0.4)
            & (r <= outer + 0.4)
            & (side * (z - bottom) >= -0.06)
            & (side * (mouth - z) >= -0.06)
            & ((np.abs(nz) < 0.95) | (np.abs(z - bottom) < 0.06))
        )
        return Recess(side, inner, outer, bottom, mouth, _ranges(mask))

    def keyway(self, loop: FloatArray, bore: Hole) -> Keyway | None:
        c = bore.circle
        xy = loop - (c.x, c.y)
        r = np.linalg.norm(xy, axis=1)
        enlarged = xy[r > c.radius + 0.45]
        if len(enlarged) < 3 or len(enlarged) > len(loop) * 0.55:
            return None
        axis = enlarged.mean(axis=0)
        if np.linalg.norm(axis) < c.radius * 0.7:
            return None
        axis /= np.linalg.norm(axis)
        lateral = np.array([-axis[1], axis[0]])
        along = enlarged @ axis
        across = enlarged @ lateral
        width = float(np.ptp(across))
        top = float(max(along))
        if width < 1 or width > c.radius or top - c.radius < 0.5:
            return None
        # Нужны две параллельные стенки и плоское дно, а не просто
        # радиальный выступ произвольной формы.
        if min(along) < c.radius * 0.8 or np.count_nonzero(along > top - 0.5) < 2:
            return None
        offsets = self.centers[:, :2] - (c.x, c.y)
        mask = (
            self.wall
            & (offsets @ axis > c.radius * 0.90)
            & (np.linalg.norm(offsets, axis=1) > c.radius + 0.1)
            & (offsets @ axis <= top + 0.3)
            & (np.abs(offsets @ lateral - float(across.mean())) <= width / 2 + 0.4)
        )
        if not np.any(mask):
            return None
        return Keyway(
            width, top, math.atan2(float(axis[1]), float(axis[0])), _ranges(mask)
        )


def axial_point(
    point: tuple[float, float, float], axis: Literal["x", "y"] | None
) -> tuple[float, float, float]:
    x, y, z = point
    if axis == "x":
        return (z, y, -x)
    if axis == "y":
        return (x, -z, y)
    return point


def rotate_to_z_axis(
    triangles: list[Triangle], axis: Literal["x", "y"]
) -> list[Triangle]:
    """Канонизация лежачей детали: ось X (или Y) → ось Z, поворот 90°.

    Ось X: (x, y, z) → (z, y, −x); ось Y: (x, y, z) → (x, −z, y).
    Порядок граней сохраняется, поэтому face_ranges анализа остаются
    валидными для исходной сетки; зоны/центры возвращаются в повёрнутой
    системе — обратный разворот на фронте по полю axis_rotation.
    """

    return [
        (axial_point(normal, axis), tuple(axial_point(p, axis) for p in (a, b, c)))
        for normal, (a, b, c) in triangles
    ]


def recognize_axial_geometry(triangles: list[Triangle]) -> AxialGeometry | None:
    mesh = _Mesh(triangles)
    if not mesh.mesh.is_watertight:
        return None
    bounds = mesh.mesh.bounds
    # Контракт модуля — ось вращения вдоль Z (инцидент «червяк вдоль X»):
    # лежачую деталь (Y≈Z / X≈Z) ведёт фолбэк-планнер с размерами из
    # extents; детальный анализатор на таких сетках строил заготовку-диск
    # (сечения ⟂ Z прямоугольны, а interp-спектр по несортированным углам
    # замыливает радиальный размах).
    if rotation_axis_by_extents(bounds[1] - bounds[0]) != "z":
        return None
    z_min, z_max = float(bounds[0, 2]), float(bounds[1, 2])
    height = z_max - z_min
    z_mid = (z_min + z_max) / 2
    x, y = (float(value) for value in bounds.mean(axis=0)[:2])
    section_z = z_mid + min(0.123, height * 0.005)
    loops = mesh.section(section_z)
    if not loops:
        return None
    radius = float(np.max(np.linalg.norm(loops[0] - (x, y), axis=1)))
    if radius < 1:
        return None
    # Плоские стенки многогранной детали не образуют осевого профиля.
    radial, _ = _spectrum(loops[0], x, y)
    if np.ptp(radial) > radius * 0.16:
        return None
    bore: Hole | None = None
    holes: list[Hole] = []
    keyway: Keyway | None = None
    for loop in loops[1:]:
        circle = _fit_circle(loop)
        if circle is not None and math.hypot(circle.x - x, circle.y - y) > 0.7:
            if (hole := mesh.hole(circle)) is not None:
                holes.append(hole)
            continue
        radii = np.linalg.norm(loop - (x, y), axis=1)
        bore_r = circle.radius if circle is not None else float(np.quantile(radii, 0.2))
        if radius * 0.03 < bore_r < radius * 0.85 and max(radii) < bore_r * 1.4:
            candidate = mesh.hole(Circle(x, y, bore_r))
            if (
                candidate is not None
                and candidate.z_max - candidate.z_min > height * 0.6
            ):
                bore = candidate
                keyway = mesh.keyway(loop, bore)
    dz = min(0.6, height * 0.025)
    neighbor = mesh.section(section_z + dz)
    gear = mesh.gear(loops[0], neighbor[0], x, y, dz) if neighbor else None
    if not (gear or holes or keyway):
        return None
    recesses: list[Recess] = []
    for side in (1, -1):
        for fraction in (0.25, 0.35, 0.15):
            section = mesh.section(z_mid + side * height * fraction)
            recess = mesh.recess(
                section,
                x,
                y,
                z_mid,
                side,
                bore.circle.radius if bore else 0,
                radius,
                (gear.z_max if side > 0 else gear.z_min) if gear else None,
            )
            if recess is not None:
                recesses.append(recess)
                break
    return AxialGeometry(
        x,
        y,
        z_min,
        z_max,
        float(np.max(np.linalg.norm(mesh.vertices[:, :, :2] - (x, y), axis=2))),
        bore,
        tuple(holes),
        keyway,
        gear,
        tuple(recesses),
        len(triangles),
    )


@dataclass(frozen=True)
class _OpeningProfile:
    center: tuple[float, float]
    width: float
    length: float
    angle: float
    polygon: Polygon
    circle: Circle | None


def _opening_profile(loop: FloatArray) -> _OpeningProfile | None:
    polygon = Polygon(loop)
    if not polygon.is_valid or polygon.area < 1:
        return None
    circle = _fit_circle(loop)
    if circle:
        return _OpeningProfile(
            (circle.x, circle.y),
            2 * circle.radius,
            2 * circle.radius,
            0,
            polygon,
            circle,
        )
    box = polygon.minimum_rotated_rectangle
    if not isinstance(box, Polygon):
        return None
    corners = np.asarray(box.exterior.coords[:4], dtype=float)
    vectors = np.roll(corners, -1, axis=0) - corners
    dimensions = np.linalg.norm(vectors, axis=1)
    width, length = float(dimensions.min()), float(dimensions.max())
    if width < 1 or length < 1.25 * width:
        return None
    axis = vectors[dimensions.argmax()] / length
    center = corners.mean(axis=0)
    span = axis * (length - width) / 2
    capsule = LineString([center - span, center + span]).buffer(width / 2)
    if polygon.intersection(capsule).area < 0.9 * polygon.union(capsule).area:
        return None
    return _OpeningProfile(
        (float(center[0]), float(center[1])),
        width,
        length,
        math.atan2(float(axis[1]), float(axis[0])),
        polygon,
        None,
    )


def _wall_components(vertices: FloatArray, mask: NDArray[np.bool_]) -> list[list[int]]:
    faces = [int(face) for face in np.flatnonzero(mask)]
    quantized = np.rint(vertices[faces] * 100_000).astype(np.int64)
    neighbors: dict[tuple[tuple[int, ...], tuple[int, ...]], list[int]] = defaultdict(
        list
    )
    keys = {}
    for face, triangle in zip(faces, quantized, strict=True):
        a, b, c = (tuple(map(int, point)) for point in triangle)
        keys[face] = [(min(p, q), max(p, q)) for p, q in ((a, b), (b, c), (c, a))]
        for key in keys[face]:
            neighbors[key].append(face)
    remaining = set(faces)
    components = []
    for face in faces:
        if face not in remaining:
            continue
        remaining.remove(face)
        component = [face]
        for current in component:
            for key in keys[current]:
                for neighbor in neighbors.pop(key, ()):
                    if neighbor in remaining:
                        remaining.remove(neighbor)
                        component.append(neighbor)
        components.append(component)
    return components


def _opening_steps(
    mesh: _Mesh, profile: _OpeningProfile, bounds: FloatArray
) -> list[RecognizedFeature]:
    offsets = mesh.centers[:, :2] - profile.center
    radial_dot = np.sum(offsets * mesh.normals[:, :2], axis=1)
    inward = radial_dot < -0.15 * profile.width
    candidate = np.flatnonzero(mesh.wall & inward)
    if not candidate.size:
        return []
    tolerance = max(0.055, profile.width * 0.012)
    xy = mesh.vertices[candidate, :, :2]
    if profile.circle:
        radii = np.linalg.norm(xy - profile.center, axis=2)
        near_wall = np.max(np.abs(radii - profile.circle.radius), axis=1) <= tolerance
    else:
        deviations = distance(profile.polygon.boundary, points(xy.reshape(-1, 2)))
        near_wall = np.max(deviations.reshape(-1, 3), axis=1) <= tolerance
    mask = np.zeros(len(mesh.vertices), dtype=bool)
    mask[candidate[near_wall]] = True
    flat = np.abs(mesh.normals[:, 2]) > 0.9
    padded = profile.polygon.buffer(tolerance)
    all_z = mesh.vertices[:, :, 2]
    tilted = (np.abs(mesh.normals[:, 2]) > 0.05) & (radial_dot < 0)
    steps = []
    for component in _wall_components(mesh.vertices, mask):
        min_faces = 8 if profile.circle else 4
        if len(component) < min_faces:
            continue
        z = mesh.vertices[component, :, 2]
        low, high = float(np.min(z)), float(np.max(z))
        if high - low < 0.25:
            continue
        ends = []
        for limit, direction in ((low, -1), (high, 1)):
            planes = np.flatnonzero(flat & (np.abs(mesh.centers[:, 2] - limit) < 0.02))
            vertices = mesh.vertices[planes, :, :2]
            floor = planes[
                contains_xy(padded, vertices[:, :, 0], vertices[:, :, 1]).all(axis=1)
            ]
            if profile.circle and not floor.size:
                # У конического дна одно ребро примыкает к цилиндру,
                # вершина лежит глубже по оси отверстия.
                axial_offset = direction * (all_z - limit)
                cone = np.flatnonzero(
                    tilted
                    & (axial_offset.min(axis=1) >= -0.02)
                    & (axial_offset.min(axis=1) <= 0.02)
                    & (axial_offset.max(axis=1) > 0.02)
                )
                xy_cone = mesh.vertices[cone, :, :2]
                radii = np.linalg.norm(xy_cone - profile.center, axis=2)
                inside = (radii.max(axis=1) <= profile.circle.radius + tolerance) & (
                    radii.min(axis=1) < profile.circle.radius - tolerance
                )
                floor = cone[inside]
            ends.append(floor)
        floor_low, floor_high = ends
        if floor_low.size and floor_high.size:
            continue
        blind = bool(floor_low.size or floor_high.size)
        if not blind and (
            low > bounds[0, 2] + tolerance or high < bounds[1, 2] - tolerance
        ):
            continue
        if floor_low.size:
            low = min(low, float(np.min(all_z[floor_low])))
        if floor_high.size:
            high = max(high, float(np.max(all_z[floor_high])))
        face_mask = np.zeros(len(mesh.vertices), dtype=bool)
        face_mask[component] = True
        face_mask[floor_low] = True
        face_mask[floor_high] = True
        x, y = profile.center
        if profile.circle:
            name = "Глухое отверстие" if blind else "Сквозное отверстие"
            title = f"{name} Ø{profile.width:.2f} × {high - low:.2f} мм"
            code = OP_DRILLING
            cut: RadialCut | ProfileCut = RadialCut(
                x, y, low, high, 0, profile.circle.radius
            )
        else:
            title = f"Паз {profile.length:.2f} × {profile.width:.2f} мм"
            code = OP_MILLING
            cut = ProfileCut(
                x,
                y,
                low,
                high,
                profile.width,
                profile.length,
                profile.angle,
                tuple(
                    (float(a), float(b))
                    for a, b in profile.polygon.exterior.coords[:-1]
                ),
            )
        steps.append(
            RecognizedFeature(
                step_order=0,
                setup_number=0,
                operation_code=code,
                title=title,
                z_start_mm=low,
                z_end_mm=high,
                diameter_mm=profile.width if profile.circle else 0,
                length_mm=high - low,
                volume_mm3=profile.polygon.area * (high - low),
                face_ranges=_ranges(face_mask),
                cut_zones=(cut,),
                method_review=True,
                setup_title="Доступ снизу" if floor_high.size else "Доступ сверху",
            )
        )
    return steps


def add_preview_openings(
    triangles: list[Triangle], plan: ProcessPlanResult
) -> ProcessPlanResult:
    """Геометрические предложения только для предварительного просмотра."""
    mesh = _Mesh(triangles)
    bounds = mesh.mesh.bounds
    low, high = (float(value) for value in bounds[:, 2])
    span = high - low
    if span <= 0 or not mesh.mesh.is_watertight:
        return plan
    heights: list[float] = []
    if len(triangles) <= 120_000:
        vertices_z, counts = np.unique(
            mesh.vertices[:, :, 2].round(3), return_counts=True
        )
        surfaces = vertices_z[np.argsort(-counts)[:8]]
        offset = min(0.05, span / 100)
        heights = sorted(
            {
                *(low + span * fraction for fraction in (0.03, 0.2, 0.5, 0.8, 0.97)),
                *(
                    float(z) + shift
                    for z in surfaces
                    for shift in (-offset, offset)
                    if low < z + shift < high
                ),
            }
        )
    openings: list[RecognizedFeature] = []
    seen = set()
    steps = list(plan.features)
    axial_drills = [
        index
        for index, step in enumerate(steps)
        if plan.part_family == PART_FAMILY_ROD
        and step.operation_code == OP_DRILLING
        and not step.face_ranges
    ]
    existing_faces = {
        face
        for step in plan.features
        for start, end in step.face_ranges
        for face in range(start, end)
    }
    for height in heights:
        for loop in mesh.section(height)[1:]:
            profile = _opening_profile(loop)
            if profile is None:
                continue
            key = tuple(
                round(value, 1)
                for value in (*profile.center, profile.width, profile.length)
            )
            if key in seen:
                continue
            seen.add(key)
            for step in _opening_steps(mesh, profile, bounds):
                faces = {
                    face
                    for start, end in step.face_ranges
                    for face in range(start, end)
                }
                if len(faces & existing_faces) * 2 > len(faces):
                    continue
                existing_faces.update(faces)
                axial_index = next(
                    (
                        index
                        for index in axial_drills
                        if profile.circle is not None
                        and math.dist(profile.center, plan.stock_center_xy) <= 0.1
                        and abs(steps[index].diameter_mm - step.diameter_mm) <= 0.15
                        and abs(steps[index].z_start_mm - step.z_start_mm) <= 1.0
                        and abs(steps[index].z_end_mm - step.z_end_mm) <= 1.0
                    ),
                    None,
                )
                if axial_index is None:
                    openings.append(step)
                else:
                    steps[axial_index] = replace(
                        steps[axial_index], face_ranges=step.face_ranges
                    )
            if len(seen) >= 48:
                break
        if len(seen) >= 48:
            break
    plan = replace(plan, features=tuple(steps))
    recesses = _recognize_surface_recesses(mesh, plan, existing_faces)
    if set(plan.non_axial_faces) - existing_faces:
        recesses.extend(_transverse_openings(triangles, mesh, plan, existing_faces))
    if recesses or (plan.non_axial_faces and len(mesh.mesh.faces) == len(triangles)):
        plan = _append_surface_recesses(plan, recesses, mesh, existing_faces)
    if not openings:
        return plan
    # Общая оценка сверления плиты заменяется найденными зонами и остатком.
    remaining = list(plan.features)
    if plan.part_family == PART_FAMILY_PLATE:
        opening_volume = math.fsum(
            item.volume_mm3 for item in openings if item.operation_code == OP_DRILLING
        )
        remaining = [
            (
                replace(
                    step,
                    title="Остальная обработка отверстий и окон",
                    method_review=True,
                    volume_mm3=max(0.0, step.volume_mm3 - opening_volume),
                )
                if step.operation_code == OP_DRILLING
                else step
            )
            for step in remaining
        ]
        remaining = [
            step
            for step in remaining
            if step.operation_code != OP_DRILLING or step.volume_mm3 > 0
        ]
    order = max((step.step_order for step in remaining), default=0)
    setup = max((step.setup_number for step in remaining), default=0) + 1
    # Соседние отверстия можно выполнить одним переходом, геометрия каждого своя.
    groups: dict[tuple[object, ...], list[RecognizedFeature]] = defaultdict(list)
    for index, step in enumerate(openings):
        group_key = (
            step.title,
            step.setup_title,
            round(step.z_start_mm, 2),
            round(step.z_end_mm, 2),
        )
        groups[
            (*group_key, None if step.operation_code == OP_DRILLING else index)
        ].append(step)
    for index, members in enumerate(
        sorted(groups.values(), key=lambda group: group[0].setup_title or "")
    ):
        step = members[0]
        requirements = None
        if (
            step.operation_code == OP_DRILLING
            and plan.stock_diameter_mm
            and plan.stock_length_mm
        ):
            requirements = OperationRequirements(
                "drilling",
                plan.stock_diameter_mm,
                plan.stock_length_mm,
                tool_diameter_mm=step.diameter_mm,
                reach_mm=step.length_mm,
            )
        order += 5
        previous = remaining[-1] if remaining else None
        if (
            previous is not None
            and previous.setup_number >= setup
            and previous.setup_title != step.setup_title
        ):
            setup += 1
        remaining.append(
            replace(
                step,
                step_order=order,
                setup_number=setup,
                feature_id=f"opening-{index + 1}",
                title=(
                    f"{len(members)} × {step.title}" if len(members) > 1 else step.title
                ),
                hole_count=len(members),
                volume_mm3=math.fsum(item.volume_mm3 for item in members),
                cut_zones=tuple(cut for item in members for cut in item.cut_zones),
                face_ranges=tuple(
                    sorted(span for item in members for span in item.face_ranges)
                ),
                requirements=requirements,
            )
        )
    return replace(plan, features=tuple(remaining), mesh_face_count=len(triangles))


@dataclass(frozen=True)
class _RecessOutline:
    center: tuple[float, float]
    width: float
    length: float
    angle: float
    shape: Literal["round", "closed_slot", "open_slot", "rectangle", "pocket"]


@dataclass(frozen=True)
class _ShaftReference:
    axis: FloatArray
    radial_zero: FloatArray
    axial_extent: tuple[float, float]


def _surface_shaft_reference(
    mesh: _Mesh, plan: ProcessPlanResult
) -> _ShaftReference | None:
    axis = np.array([0.0, 0.0, 1.0]) if plan.part_family == PART_FAMILY_ROD else None
    moments = mesh.mesh.principal_inertia_components
    if moments[0] < 0.55 * moments[1] and moments[1] > 0.9 * moments[2]:
        # Ось малого момента сохраняется при повороте. По нормалям
        # цилиндрическая стенка отличается от граней квадратного бруса.
        candidate = np.array(mesh.mesh.principal_inertia_vectors[0], dtype=float)
        candidate *= np.sign(candidate[np.argmax(np.abs(candidate))])
        offsets = mesh.centers - mesh.mesh.center_mass
        radial = offsets - np.outer(offsets @ candidate, candidate)
        side = np.abs(mesh.normals @ candidate) < 0.1
        circular = np.sum(radial * mesh.normals, axis=1) > (
            0.985 * np.linalg.norm(radial, axis=1)
        )
        areas = mesh.mesh.area_faces
        aligned = axis is not None and abs(candidate[2]) > 0.9998
        if not aligned and np.sum(areas[side & circular]) > 0.7 * np.sum(areas[side]):
            axis = candidate
    if axis is None:
        return None
    reference = np.array([1.0, 0.0, 0.0] if abs(axis[0]) < 0.9 else [0.0, 1.0, 0.0])
    reference -= (reference @ axis) * axis
    reference /= np.linalg.norm(reference)
    span = mesh.mesh.vertices @ axis
    return _ShaftReference(axis, reference, (float(np.min(span)), float(np.max(span))))


def _recess_outline(polygon: Polygon) -> _RecessOutline | None:
    rectangle = polygon.minimum_rotated_rectangle
    if not isinstance(rectangle, Polygon):
        return None
    corners = np.asarray(rectangle.exterior.coords[:4], dtype=float)
    vectors = np.roll(corners, -1, axis=0) - corners
    sizes = np.linalg.norm(vectors, axis=1)
    width, length = float(sizes.min()), float(sizes.max())
    if width < 0.65:
        return None
    axis = vectors[sizes.argmax()] / length
    center = corners.mean(axis=0)
    radius = width / 2
    angle = math.atan2(float(axis[1]), float(axis[0]))
    shape: Literal["round", "closed_slot", "open_slot", "rectangle", "pocket"] = (
        "pocket"
    )

    def similarity(other: Polygon) -> float:
        return float(polygon.intersection(other).area / polygon.union(other).area)

    if polygon.area >= 0.97 * rectangle.area and all(
        polygon.boundary.distance(Point(corner)) <= 0.02 * width for corner in corners
    ):
        shape = "rectangle"
    elif length <= 1.04 * width and similarity(Point(center).buffer(radius)) >= 0.94:
        shape = "round"
    elif length >= 1.18 * width:
        core = axis * (length / 2 - radius)
        closed = similarity(LineString([center - core, center + core]).buffer(radius))
        opened = max(
            similarity(
                LineString(
                    [center + direction * axis * length / 2, center - direction * core]
                )
                .buffer(radius)
                .intersection(rectangle)
            )
            for direction in (-1, 1)
        )
        if max(closed, opened) >= 0.94:
            shape = "closed_slot" if closed >= opened else "open_slot"
    return _RecessOutline(
        (float(center[0]), float(center[1])), width, length, angle, shape
    )


def _recognize_surface_recesses(
    mesh: _Mesh, plan: ProcessPlanResult, existing_faces: set[int]
) -> list[RecognizedFeature]:
    # Индексы после сварки вершин STL должны по-прежнему указывать на те же грани.
    if len(mesh.mesh.faces) != len(mesh.vertices):
        return []
    shaft = _surface_shaft_reference(mesh, plan)
    groups = mesh.mesh.facets
    facet_id = np.full(len(mesh.vertices), -1, dtype=int)
    for index, group in enumerate(groups):
        facet_id[group] = index

    pairs = mesh.mesh.face_adjacency
    edge = mesh.mesh.vertices[mesh.mesh.face_adjacency_edges]
    edge_lengths = np.linalg.norm(edge[:, 1] - edge[:, 0], axis=1)
    perpendicular = (
        np.abs(np.sum(mesh.normals[pairs[:, 0]] * mesh.normals[pairs[:, 1]], axis=1))
        < 0.22
    )
    contacts: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for (a, b), size in zip(
        pairs[perpendicular], edge_lengths[perpendicular], strict=True
    ):
        if facet_id[a] >= 0:
            contacts[int(facet_id[a])].append((int(b), float(size)))
        if facet_id[b] >= 0:
            contacts[int(facet_id[b])].append((int(a), float(size)))

    recesses = []
    for index, contacts_at_floor in contacts.items():
        group = groups[index]
        if len(contacts_at_floor) < 2 or sum(
            int(face) in existing_faces for face in group
        ) * 2 > len(group):
            continue
        try:
            feature = _surface_recess(mesh, shaft, group, contacts_at_floor)
        except GEOSException:
            continue
        if feature is not None:
            existing_faces.update(
                face
                for start, stop in feature.face_ranges
                for face in range(start, stop)
            )
            recesses.append(feature)
    return recesses


def _surface_recess(
    mesh: _Mesh,
    shaft: _ShaftReference | None,
    group: NDArray[np.int_],
    contacts: list[tuple[int, float]],
) -> RecognizedFeature | None:
    floor = mesh.vertices[group]
    origin = floor.reshape(-1, 3).mean(axis=0)
    normal = mesh.normals[group[0]].copy()
    normal /= np.linalg.norm(normal)
    side, lengths = zip(*contacts, strict=True)
    adjacent = np.asarray(side, dtype=int)
    rises = np.max((mesh.vertices[adjacent] - origin) @ normal, axis=1) > 0.06
    facing_in = (
        np.sum((origin - mesh.centers[adjacent]) * mesh.normals[adjacent], axis=1)
        > 0.06
    )
    covered = math.fsum(np.asarray(lengths)[rises & facing_in])
    if covered < 1:
        return None

    u = np.eye(3)[np.argmin(np.abs(normal))]
    u -= (u @ normal) * normal
    u /= np.linalg.norm(u)
    v = np.cross(normal, u)
    local = np.column_stack((u, v))
    contour = union_all(polygons((floor - origin) @ local))
    if not isinstance(contour, Polygon) or contour.interiors or contour.area < 1:
        return None
    outline = _recess_outline(contour)
    if (
        outline is None
        or covered < (0.68 if outline.shape == "pocket" else 0.48) * contour.length
    ):
        return None
    interior = contour.representative_point()
    approach = origin + interior.x * u + interior.y * v + 1e-4 * normal
    if mesh.mesh.ray.intersects_any([approach], [normal])[0]:
        return None

    # Стенки могут иметь несколько некомпланарных фасеток (скруглённый конец).
    # Их проекция должна совпадать с фактической границей дна.
    xy = (mesh.centers - origin) @ local
    min_x, min_y, max_x, max_y = contour.bounds
    tolerance = max(0.04, 0.006 * outline.width)
    possible = np.flatnonzero(
        (np.abs(mesh.normals @ normal) < 0.22)
        & ((mesh.centers - origin) @ normal >= -tolerance)
        & (xy[:, 0] >= min_x - tolerance)
        & (xy[:, 0] <= max_x + tolerance)
        & (xy[:, 1] >= min_y - tolerance)
        & (xy[:, 1] <= max_y + tolerance)
    )
    points_on_wall = mesh.vertices[possible] - origin
    projected = points_on_wall @ local
    deviations = distance(contour.boundary, points(projected.reshape(-1, 2)))
    wall = np.zeros(len(mesh.vertices), dtype=bool)
    wall[possible[np.max(deviations.reshape(-1, 3), axis=1) <= tolerance]] = True
    connected = set(int(face) for face in adjacent[rises & facing_in] if wall[face])
    if not connected:
        return None
    for component in _wall_components(mesh.vertices, wall):
        if not connected.isdisjoint(component):
            connected.update(component)
    wall_ids = sorted(connected)
    signed_height = (mesh.vertices[wall_ids] - origin) @ normal
    depth = float(np.max(signed_height))
    if depth < 0.10:
        return None
    selected = np.zeros(len(mesh.vertices), dtype=bool)
    selected[group] = True
    selected[wall_ids] = True
    z_values = mesh.vertices[selected, :, 2]
    z0, z1 = float(np.min(z_values)), float(np.max(z_values))
    axis = math.cos(outline.angle) * u + math.sin(outline.angle) * v
    shape = outline.shape
    if shape == "rectangle" and any(
        float(np.max((mesh.vertices - mesh.vertices[face, 0]) @ mesh.normals[face]))
        <= tolerance
        for face in adjacent[~rises]
    ):
        shape = "open_slot"
    name = {
        "closed_slot": "Паз со скруглёнными концами",
        "open_slot": "Паз с открытым концом",
        "rectangle": "Прямоугольный карман",
        "pocket": "Карман с произвольным контуром",
        "round": "Глухое отверстие",
    }[shape]
    code = OP_DRILLING if shape == "round" else OP_MILLING
    if (
        shaft is not None
        and abs(axis @ shaft.axis) > 0.9
        and abs(normal @ shaft.axis) < 0.22
        and shape in ("closed_slot", "open_slot")
    ):
        axial = mesh.vertices[selected] @ shaft.axis
        tip_distance = min(
            abs(float(np.min(axial)) - shaft.axial_extent[0]),
            abs(float(np.max(axial)) - shaft.axial_extent[1]),
        )
        if shape == "open_slot" and tip_distance > 0.2:
            name = "Паз с выходом на уступ"
        else:
            name = (
                "Шпоночный паз"
                if shape == "closed_slot"
                else "Шпоночный паз с выходом на торец"
            )
            code = "keyway"
    diameter = outline.width if shape == "round" else 0.0
    dims = (
        f"Ø{diameter:.2f} × {depth:.2f}"
        if diameter
        else f"{outline.length:.2f} × {outline.width:.2f} × {depth:.2f}"
    )
    cut = ProfileCut(
        *outline.center,
        0.0,
        depth,
        outline.width,
        outline.length,
        outline.angle,
        tuple((float(x), float(y)) for x, y in contour.exterior.coords[:-1]),
        CutFrame(_vec3(origin), _vec3(u), _vec3(v), _vec3(normal)),
    )
    azimuth = None
    if shaft is not None and abs(normal @ shaft.axis) < 0.22:
        radial_quarter = np.cross(shaft.axis, shaft.radial_zero)
        azimuth = (
            math.degrees(
                math.atan2(
                    float(normal @ radial_quarter), float(normal @ shaft.radial_zero)
                )
            )
            % 360
        )
    recess_kind: Literal["pocket", "slot"] | None = None
    if shape in ("closed_slot", "open_slot"):
        recess_kind = "slot"
    elif shape in ("rectangle", "pocket"):
        recess_kind = "pocket"
    return RecognizedFeature(
        step_order=0,
        setup_number=0,
        operation_code=code,
        title=f"{name} · {dims} мм",
        z_start_mm=z0,
        z_end_mm=z1,
        diameter_mm=diameter,
        length_mm=depth if diameter else outline.length,
        volume_mm3=contour.area * depth,
        face_ranges=_ranges(selected),
        cut_zones=(cut,),
        method_review=True,
        azimuth_deg=azimuth,
        recess_kind=recess_kind,
    )


def _vec3(vector: FloatArray) -> tuple[float, float, float]:
    return float(vector[0]), float(vector[1]), float(vector[2])


@dataclass(frozen=True)
class _Passage:
    feature: RecognizedFeature
    faces: set[int]
    stop_face: int | None


def _transverse_openings(
    triangles: list[Triangle],
    mesh: _Mesh,
    plan: ProcessPlanResult,
    assigned: set[int],
) -> list[RecognizedFeature]:
    shaft = _surface_shaft_reference(mesh, plan)
    if shaft is None:
        return []
    outside = set(plan.non_axial_faces) - assigned
    wall_groups = [group for group in mesh.mesh.facets if not outside.isdisjoint(group)]
    wall_groups.sort(
        key=lambda group: float(mesh.mesh.area_faces[group].sum()), reverse=True
    )
    normals = [shaft.radial_zero, np.cross(shaft.axis, shaft.radial_zero)]
    # Стенки анизотропного окна задают собственное поперечное направление.
    for group in wall_groups:
        wall_normal = mesh.normals[group[0]]
        if abs(wall_normal @ shaft.axis) > 0.1:
            continue
        direction = np.cross(shaft.axis, wall_normal)
        direction /= np.linalg.norm(direction)
        if all(abs(direction @ previous) < 0.998 for previous in normals):
            normals.append(direction)
        if len(normals) >= 5:
            break
    candidates: list[_Passage] = []
    for normal in normals:
        u = shaft.axis
        v = np.cross(normal, u)
        basis = np.column_stack((u, v, normal))
        local = _Mesh(triangles, basis)
        if len(local.mesh.faces) != len(triangles):
            continue
        candidates.extend(_passage_candidates(local, basis, outside, wall_groups[:10]))

    openings = []
    passage_faces: set[int] = set()
    adjacent = mesh.mesh.face_adjacency
    for candidate in sorted(candidates, key=lambda item: item.stop_face is not None):
        if candidate.faces & assigned:
            continue
        if candidate.stop_face is not None:
            if candidate.stop_face not in passage_faces:
                continue
            on_branch = np.isin(adjacent, tuple(candidate.faces))
            neighbors = adjacent[on_branch.any(axis=1) & ~on_branch.all(axis=1)]
            if passage_faces.isdisjoint(neighbors.ravel()):
                continue
        assigned.update(candidate.faces)
        if candidate.stop_face is None:
            passage_faces.update(candidate.faces)
        openings.append(candidate.feature)
    return openings


def _passage_candidates(
    mesh: _Mesh,
    basis: FloatArray,
    outside: set[int],
    wall_groups: list[NDArray[np.int_]],
) -> list[_Passage]:
    low, high = (float(value) for value in mesh.mesh.bounds[:, 2])
    span = high - low
    # Пересечение вырезов может разомкнуть контур в средней плоскости.
    sample_heights = [
        low + span * fraction for fraction in (0.5, 0.26, 0.74, 0.34, 0.66, 0.18, 0.82)
    ]
    # Стенка узкой шейки может лежать между уровнями общего габарита.
    for group in wall_groups:
        if abs(mesh.normals[group[0], 2]) >= 0.22:
            continue
        depths = mesh.vertices[group, :, 2]
        start, end = float(np.min(depths)), float(np.max(depths))
        if end - start < 0.5 or sum(start < z < end for z in sample_heights) >= 2:
            continue
        for fraction in (0.25, 0.55, 0.8):
            height = start + (end - start) * fraction
            if all(abs(height - other) > 0.08 for other in sample_heights):
                sample_heights.append(height)
    contours: list[tuple[Polygon, list[float]]] = []
    for height in sample_heights:
        polygons_at_height = [Polygon(loop) for loop in mesh.section(height)]
        for index, contour in enumerate(polygons_at_height):
            if not contour.is_valid or contour.area < 1:
                continue
            parents = sum(
                parent.is_valid and parent.contains(contour)
                for parent in polygons_at_height[:index]
            )
            if parents % 2 == 0:
                continue
            for reference, heights in contours:
                if reference.hausdorff_distance(contour) <= 0.06:
                    heights.append(height)
                    break
            else:
                contours.append((contour, [height]))
    candidates = []
    for contour, heights in contours:
        if len(heights) < 2:
            continue
        try:
            candidate = _passage(mesh, contour, heights, basis, outside)
        except GEOSException:
            continue
        if candidate is not None:
            candidates.append(candidate)
    return candidates


def _passage(
    mesh: _Mesh,
    contour: Polygon,
    heights: list[float],
    basis: FloatArray,
    outside: set[int],
) -> _Passage | None:
    outline = _recess_outline(contour)
    if outline is None:
        return None
    point = contour.representative_point()
    height = heights[0]
    hits = mesh.mesh.ray.intersects_first(
        [[point.x, point.y, height]] * 2, [[0, 0, -1], [0, 0, 1]]
    )
    if np.all(hits >= 0):
        return None
    stop_face = int(max(hits)) if np.any(hits >= 0) else None

    tolerance = max(0.055, 0.006 * outline.width)
    xy = mesh.vertices[:, :, :2]
    facing_in = (
        np.sum((outline.center - mesh.centers[:, :2]) * mesh.normals[:, :2], axis=1)
        > 0.05
    )
    min_x, min_y, max_x, max_y = contour.bounds
    centers = mesh.centers
    band = (
        (centers[:, 0] >= min_x - tolerance)
        & (centers[:, 0] <= max_x + tolerance)
        & (centers[:, 1] >= min_y - tolerance)
        & (centers[:, 1] <= max_y + tolerance)
    )
    possible = np.flatnonzero(mesh.wall & facing_in & band)
    deviations = distance(contour.boundary, points(xy[possible].reshape(-1, 2)))
    mask = np.zeros(len(mesh.vertices), dtype=bool)
    mask[possible[np.max(deviations.reshape(-1, 3), axis=1) <= tolerance]] = True
    selected = np.zeros(len(mesh.vertices), dtype=bool)
    for component in _wall_components(mesh.vertices, mask):
        depths = mesh.vertices[component, :, 2]
        low, high = float(np.min(depths)), float(np.max(depths))
        if any(low < level < high for level in heights):
            selected[component] = True
    wall_ids = np.flatnonzero(selected)
    if outside.isdisjoint(wall_ids):
        return None
    covered_heights = 0
    for level in heights:
        segments = trimesh.intersections.mesh_plane(
            mesh.mesh, [0, 0, 1], [0, 0, level], local_faces=wall_ids
        )
        perimeter = float(np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1).sum())
        if perimeter >= 0.9 * contour.length:
            covered_heights += 1
    if covered_heights < 2:
        return None

    # Соседние наклонные грани кромки, направленные внутрь окна,
    # образуют фаску. Проверяем их в той же плоскости, что и стенки.
    extra = max(0.3, outline.width / 4)
    margin = contour.buffer(extra)
    wall_centers = centers[wall_ids, 2]
    middle = float((np.min(wall_centers) + np.max(wall_centers)) / 2)
    bevel_candidate = np.flatnonzero(
        facing_in
        & (np.abs(mesh.normals[:, 2]) >= 0.25)
        & (np.abs(mesh.normals[:, 2]) <= 0.95)
        & ((centers[:, 2] - middle) * mesh.normals[:, 2] > 0)
        & contains_xy(margin, centers[:, 0], centers[:, 1])
    )
    bevel_vertices = xy[bevel_candidate]
    within_margin = contains_xy(
        margin, bevel_vertices[:, :, 0], bevel_vertices[:, :, 1]
    )
    bevel_candidate = bevel_candidate[within_margin.all(axis=1)]
    bevel_mask = np.zeros(len(mesh.vertices), dtype=bool)
    bevel_mask[bevel_candidate] = True
    if stop_face is not None:
        # У ответвления кромка входа расположена со стороны открытого луча.
        # Скругления и фаски в месте стыка могут принадлежать основному каналу.
        entrance = 1 if hits[1] < 0 else -1
        bevel_mask &= (centers[:, 2] - middle) * entrance > 0
    pairs = mesh.mesh.face_adjacency
    touching = set(pairs[selected[pairs[:, 0]] & bevel_mask[pairs[:, 1]], 1])
    touching.update(pairs[bevel_mask[pairs[:, 0]] & selected[pairs[:, 1]], 0])
    bevel_faces = np.zeros(len(mesh.vertices), dtype=bool)
    for component in _wall_components(mesh.vertices, bevel_mask):
        if not touching.isdisjoint(component):
            bevel_faces[component] = True
    selected |= bevel_faces

    depths = mesh.vertices[selected, :, 2]
    lo, hi = float(np.min(depths)), float(np.max(depths))
    frame = CutFrame(
        (0.0, 0.0, 0.0), _vec3(basis[:, 0]), _vec3(basis[:, 1]), _vec3(basis[:, 2])
    )
    profile = ProfileCut(
        *outline.center,
        lo,
        hi,
        outline.width,
        outline.length,
        outline.angle,
        tuple((float(x), float(y)) for x, y in contour.exterior.coords[:-1]),
        frame,
    )
    original = mesh.vertices[selected] @ basis.T
    z0, z1 = float(np.min(original[:, :, 2])), float(np.max(original[:, :, 2]))
    diameter = outline.width if outline.shape == "round" else 0.0
    through = stop_face is None
    if diameter:
        code = OP_DRILLING
        name = "Поперечное сквозное отверстие" if through else "Поперечное отверстие"
        title = f"{name} Ø{diameter:.2f} мм"
    else:
        code = OP_MILLING
        name = "Фрезерование сквозного окна" if through else "Фрезерование окна"
        size = f"{outline.length:.2f} × {outline.width:.2f} мм"
        title = f"{name} · {size}"
    if not through:
        title += " · выход в соседний канал"
    if np.any(bevel_faces):
        title += " · фаски"
    feature = RecognizedFeature(
        step_order=0,
        setup_number=0,
        operation_code=code,
        title=title,
        z_start_mm=z0,
        z_end_mm=z1,
        diameter_mm=diameter,
        length_mm=hi - lo,
        volume_mm3=contour.area * (hi - lo),
        cut_zones=(profile,),
        face_ranges=_ranges(selected),
        method_review=True,
        through=through,
        opens_into_passage=not through,
    )
    return _Passage(feature, set(np.flatnonzero(selected)), stop_face)


def _append_surface_recesses(
    plan: ProcessPlanResult,
    recesses: list[RecognizedFeature],
    mesh: _Mesh,
    assigned: set[int],
) -> ProcessPlanResult:
    generic = (
        [
            step
            for step in plan.features
            if step.operation_code == OP_MILLING and not step.face_ranges
        ]
        if plan.part_family == PART_FAMILY_ROD
        else []
    )
    steps = [step for step in plan.features if step not in generic]
    setup = (
        generic[0].setup_number
        if generic
        else max((step.setup_number for step in steps), default=0) + 1
    )
    order = max((step.step_order for step in steps), default=0)
    for index, feature in enumerate(
        sorted(recesses, key=lambda step: (step.opens_into_passage, step.z_start_mm)), 1
    ):
        steps.append(
            replace(
                feature,
                step_order=order + index * 5,
                setup_number=setup,
                setup_title="Обработка пазов и отверстий",
                feature_id=f"surface-recess-{index}",
            )
        )
    if generic:
        # Остаточные грани показываем отдельными связанными областями.
        # Получившаяся поверхность известна, назначение перехода требует проверки.
        mask = np.zeros(len(mesh.vertices), dtype=bool)
        mask[list(set(plan.non_axial_faces) - assigned)] = True
        order += len(recesses) * 5
        for component in _wall_components(mesh.vertices, mask):
            if np.sum(mesh.mesh.area_faces[component]) <= 25.0:
                continue
            z = mesh.vertices[component, :, 2]
            start, end = float(np.min(z)), float(np.max(z))
            selected = np.zeros(len(mesh.vertices), dtype=bool)
            selected[component] = True
            order += 5
            steps.append(
                RecognizedFeature(
                    step_order=order,
                    setup_number=setup,
                    operation_code=OP_MILLING,
                    title="Внеосевая поверхность · требуется уточнение",
                    z_start_mm=start,
                    z_end_mm=end,
                    diameter_mm=0,
                    length_mm=end - start,
                    volume_mm3=0,
                    face_ranges=_ranges(selected),
                    method_review=True,
                    setup_title="Обработка пазов и отверстий",
                    feature_id=f"unassigned-{order}",
                )
            )
    return replace(plan, features=tuple(steps), mesh_face_count=len(mesh.vertices))


def bind_shaft_surfaces(
    triangles: list[Triangle], plan: ProcessPlanResult
) -> ProcessPlanResult:
    vertices = np.asarray([verts for _, verts in triangles], dtype=np.float64)
    centers = vertices.mean(axis=1)
    normals = np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0])
    length = np.linalg.norm(normals, axis=1)
    z = vertices[:, :, 2]
    z_limits = (float(np.min(z)), float(np.max(z)))
    local = vertices[:, :, :2] - plan.stock_center_xy
    radii = np.linalg.norm(local, axis=2)
    outward = (
        np.sum((centers[:, :2] - plan.stock_center_xy) * normals[:, :2], axis=1) > 0
    )
    features = []
    for step in plan.features:
        if step.operation_code == OP_TURNING_FINISH and step.diameter_mm > 0:
            mask = outward & (np.abs(normals[:, 2]) <= 0.1 * length)
            mask &= np.max(np.abs(radii - step.diameter_mm / 2), axis=1) <= 0.055
            spans = step.zone_segments or ((step.z_start_mm, step.z_end_mm),)
            coverage = np.zeros(len(triangles), dtype=bool)
            for start, stop in spans:
                coverage |= (z.min(axis=1) >= start - 0.06) & (
                    z.max(axis=1) <= stop + 0.06
                )
            mask &= coverage
        elif step.operation_code == OP_FACING:
            mask = np.zeros(len(triangles), dtype=bool)
            for limit in z_limits:
                if step.z_start_mm - 0.06 <= limit <= step.z_end_mm + 0.06:
                    mask |= np.max(np.abs(z - limit), axis=1) <= 0.02
            mask &= (length > 0) & (np.abs(normals[:, 2]) >= 0.98 * length)
        else:
            features.append(step)
            continue
        features.append(replace(step, face_ranges=_ranges(mask)))
    return replace(plan, features=tuple(features))
