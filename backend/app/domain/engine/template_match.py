"""Сопоставление шаблонных элементов с геометрией модели.

Шаблонные HOLE_ARRAY/RECT_POCKET не несут координат: в расчёте по модели
элемент относится к детали только тогда, когда в сетке есть соответствующая
полость. Перепись полостей идёт по граням замкнутой сетки:

1. Грани сцепляются через общее ребро, если их нормали отличаются меньше
   угла сглаживания: стенка отверстия образует связную компоненту, а торцы,
   фаски и дно от неё отделяются.
2. Компонента — цилиндрическая стенка, если нормали её «ядра» перпендикулярны
   одной оси (минимальное собственное значение ковариации нормалей ≈ 0,
   среднее отлично от нуля). Ядро — грани, перпендикулярные оси-кандидату,
   поэтому конус сверла на дне глухого отверстия распознаванию не мешает.
   Вогнутая стенка (нормали смотрят к оси) — отверстие, выпуклая — наружная
   поверхность.
3. Прямоугольная выборка — пара плоских стенок с противоположными нормалями,
   обращёнными друг к другу и перекрывающимися по остальным осям; ширина —
   расстояние между стенками.

Диаметр — медианный радиус вершин ядра: вершины тесселированного цилиндра
лежат на истинной окружности, поэтому объявленный Ø совпадает с сеткой.
Ось не привязана к координатным осям: наклонные отверстия распознаются тоже.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import trimesh
from numpy.typing import NDArray

from app.domain.dto.calculation import (
    HoleArrayFeature,
    RectPocketFeature,
    TemplateElementMatchDTO,
)

FloatArray = NDArray[np.float64]
IndexArray = NDArray[np.int64]

# Соседние грани стенки сходятся под углом 360°/n: порог ниже угла фаски 45°,
# чтобы фаска не склеивалась со стенкой, но и конус дна (31°) её не разрывал.
_SMOOTH_ANGLE_DEG = 38.0
_MIN_WALL_FACES = 6
_MIN_WALL_AREA_MM2 = 2.0
_MIN_LENGTH_MM = 0.2
# Доля площади компоненты, лежащей на самой цилиндрической стенке.
_MIN_CORE_AREA_SHARE = 0.3
_CORE_NORMAL_TOLERANCE = 0.05
_AXIS_EIGEN_RATIO = 1e-4
_ARC_EIGEN_RATIO = 0.01
_PLANE_EIGEN_RATIO = 1e-6
# Допуск радиуса: вершины тесселяции лежат на окружности с точностью float32.
_RADIUS_TOLERANCE_MM = 0.05
_RADIUS_TOLERANCE_SHARE = 0.012
_MIN_RECESS_WIDTH_MM = 0.5
_MIN_RECESS_OVERLAP_MM = 1.0
_MIN_RECESS_OVERLAP_SHARE = 0.4
_MIN_PLANE_AREA_MM2 = 1.0
# Грани одной плоскости: нормаль с точностью 0,6°, разрыв отступов 0,05 мм.
_PLANE_NORMAL_DECIMALS = 2
_PLANE_OFFSET_GAP_MM = 0.05
# Плоские стенки внутри смешанной поверхности ищутся только у небольших
# компонент: спиральные и сферические поверхности дают тысячи ориентаций.
_MAX_MIXED_FACES = 4000
# Совпадение объявленного размера с сеткой: номинал и соседние ряды не смешиваются.
_SIZE_TOLERANCE_MM = 0.3
_SIZE_TOLERANCE_SHARE = 0.025
# Резьба в модели бывает по номиналу и под метчик: диапазон 0,8·D…D.
_THREAD_NOMINAL = re.compile(r"^[Mm](\d{1,3})(?:[xX]\d{1,2}(?:\.\d+)?)?$")
_THREAD_TAP_DRILL_SHARE = 0.8


@dataclass(frozen=True)
class MeshCavity:
    """Цилиндрическая полость (отверстие, расточка, цековка)."""

    diameter_mm: float
    length_mm: float
    axis: tuple[float, float, float]
    center: tuple[float, float, float]


@dataclass(frozen=True)
class MeshRecess:
    """Прямоугольная выборка (карман, паз, уступ) по ширине между стенками."""

    width_mm: float
    normal: tuple[float, float, float]
    center: tuple[float, float, float]


@dataclass(frozen=True)
class MeshOpenings:
    holes: tuple[MeshCavity, ...] = ()
    recesses: tuple[MeshRecess, ...] = ()


@dataclass(frozen=True)
class _Plane:
    """Плоский участок: направление, знак нормали, отступ и диапазоны."""

    direction: FloatArray
    sign: float
    offset: float
    basis_u: FloatArray
    basis_v: FloatArray
    u_range: tuple[float, float]
    v_range: tuple[float, float]


def _canonical(direction: FloatArray) -> FloatArray:
    # Вырожденный треугольник даёт нулевую нормаль — знак не определён.
    if not np.any(np.abs(direction) > 1e-9):
        return direction
    first = next(value for value in direction if abs(value) > 1e-9)
    return -direction if first < 0 else direction


def _basis(axis: FloatArray) -> tuple[FloatArray, FloatArray]:
    seed = (
        np.array([1.0, 0.0, 0.0]) if abs(axis[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    )
    first = np.cross(axis, seed)
    first = first / np.linalg.norm(first)
    return first, np.cross(axis, first)


def _triple(values: NDArray[np.float64]) -> tuple[float, float, float]:
    return float(values[0]), float(values[1]), float(values[2])


def _circle_center(x: FloatArray, y: FloatArray) -> tuple[float, float]:
    """Алгебраическая подгонка: x² + y² = 2·cx·x + 2·cy·y + c."""
    design = np.column_stack((2 * x, 2 * y, np.ones(len(x))))
    solution = np.linalg.lstsq(design, x * x + y * y, rcond=None)[0]
    return float(solution[0]), float(solution[1])


def _eigen(
    normals: FloatArray, area: FloatArray
) -> tuple[FloatArray, FloatArray] | None:
    """Собственные значения и векторы ковариации нормалей (вес — площадь)."""
    covariance = normals.T @ (normals * area[:, None])
    values, vectors = np.linalg.eigh(covariance)
    top = float(values[2])
    if not math.isfinite(top) or top <= 0.0:
        return None
    return values, vectors


def _smooth_components(mesh: trimesh.Trimesh) -> list[IndexArray]:
    """Компоненты граней, сцепленных рёбрами с близкими нормалями."""
    adjacency = np.asarray(mesh.face_adjacency, dtype=np.int64).reshape(-1, 2)
    angles = np.asarray(mesh.face_adjacency_angles, dtype=np.float64)
    edges = adjacency[angles < math.radians(_SMOOTH_ANGLE_DEG)]
    parts = trimesh.graph.connected_components(edges, nodes=np.arange(len(mesh.faces)))
    return [np.asarray(part, dtype=np.int64) for part in parts]


def _cavity(
    corners: FloatArray,
    normals: FloatArray,
    area: FloatArray,
    vectors: FloatArray,
) -> MeshCavity | None:
    """Вогнутая цилиндрическая стенка либо None (плоскость, конус, наружная)."""
    axis = vectors[:, 0]
    # Ядро — грани, перпендикулярные оси-кандидату: отделяет стенку от
    # конуса дна, склеившегося с ней при тупом угле сверления.
    core = np.abs(normals @ axis) <= _CORE_NORMAL_TOLERANCE
    core_area = area[core]
    if np.count_nonzero(core) < _MIN_WALL_FACES:
        return None
    if float(core_area.sum()) < _MIN_CORE_AREA_SHARE * float(area.sum()):
        return None
    eigen = _eigen(normals[core], core_area)
    if eigen is None:
        return None
    values, vectors = eigen
    if float(values[0]) > _AXIS_EIGEN_RATIO * float(values[2]) or float(
        values[1]
    ) < _ARC_EIGEN_RATIO * float(values[2]):
        return None
    axis = vectors[:, 0]
    core_corners = corners[core]
    points = core_corners.reshape(-1, 3)
    origin = points.mean(axis=0)
    basis_u, basis_v = _basis(axis)
    x = (points - origin) @ basis_u
    y = (points - origin) @ basis_v
    center_x, center_y = _circle_center(x, y)
    radii = np.hypot(x - center_x, y - center_y)
    radius = float(np.median(radii))
    tolerance = max(_RADIUS_TOLERANCE_MM, _RADIUS_TOLERANCE_SHARE * radius)
    if radius <= 0.1 or float(np.max(np.abs(radii - radius))) > tolerance:
        return None
    offsets = np.column_stack(
        (
            (core_corners.mean(axis=1) - origin) @ basis_u - center_x,
            (core_corners.mean(axis=1) - origin) @ basis_v - center_y,
        )
    )
    radial = np.column_stack((normals[core] @ basis_u, normals[core] @ basis_v))
    # Стенка отверстия смотрит нормалью к оси: dot < 0, наружная — от оси.
    orientation = float(np.sum(np.sum(radial * offsets, axis=1) * core_area))
    if orientation >= 0.0:
        return None
    along = (points - origin) @ axis
    length = float(np.max(along) - np.min(along))
    if length < _MIN_LENGTH_MM or float(core_area.sum()) < _MIN_WALL_AREA_MM2:
        return None
    return MeshCavity(
        diameter_mm=round(2 * radius, 3),
        length_mm=round(length, 3),
        axis=(float(axis[0]), float(axis[1]), float(axis[2])),
        center=_triple(origin + center_x * basis_u + center_y * basis_v),
    )


def _plane_labels(normals: FloatArray, centers: FloatArray) -> IndexArray:
    """Метки плоских участков: грани одной ориентации и отступа.

    Гладко сцепленная компонента может содержать несколько плоских стенок
    (паз со скруглёнными торцами): их разделяют нормаль и отступ плоскости.
    """
    rows = np.arange(len(normals))
    leading = np.argmax(np.abs(normals) > 1e-9, axis=1)
    signs = np.where(normals[rows, leading] < 0.0, -1.0, 1.0)
    oriented = normals * signs[:, None]
    offsets = np.einsum("ij,ij->i", centers, oriented)
    _, normal_labels = np.unique(
        np.round(oriented, _PLANE_NORMAL_DECIMALS), axis=0, return_inverse=True
    )
    normal_labels = np.asarray(normal_labels).reshape(-1)
    labels = np.empty(len(normals), dtype=np.int64)
    next_label = 0
    for group in np.unique(normal_labels):
        members = np.flatnonzero(normal_labels == group)
        order = members[np.argsort(offsets[members], kind="stable")]
        breaks = np.flatnonzero(np.diff(offsets[order]) > _PLANE_OFFSET_GAP_MM) + 1
        for chunk in np.split(order, breaks):
            labels[chunk] = next_label
            next_label += 1
    return labels


def _plane(corners: FloatArray, normals: FloatArray, area: FloatArray) -> _Plane | None:
    actual = normals[0]
    # Группа вырожденных треугольников (нулевая нормаль) плоскостью не считается.
    if float(np.linalg.norm(actual)) < 0.5:
        return None
    normal = _canonical(actual)
    points = corners.reshape(-1, 3)
    basis_u, basis_v = _basis(normal)
    projected = points - (points @ normal)[:, None] * normal
    u = projected @ basis_u
    v = projected @ basis_v
    u_range = (float(np.min(u)), float(np.max(u)))
    v_range = (float(np.min(v)), float(np.max(v)))
    if (
        float(area.sum()) < _MIN_PLANE_AREA_MM2
        or u_range[1] - u_range[0] < _MIN_RECESS_OVERLAP_MM
        or v_range[1] - v_range[0] < _MIN_RECESS_OVERLAP_MM
    ):
        return None
    return _Plane(
        direction=normal,
        sign=1.0 if float(normal @ actual) >= 0 else -1.0,
        offset=float(np.mean(points @ normal)),
        basis_u=basis_u,
        basis_v=basis_v,
        u_range=u_range,
        v_range=v_range,
    )


def _facing_gap(positive: _Plane, negative: _Plane) -> float:
    """Зазор между параллельными стенками, обращёнными нормалями друг к другу.

    Стенка с нормалью вдоль направления должна быть ближе к началу координат:
    вторая стенка лежит по направлению её нормали.
    """
    return negative.offset - positive.offset


def _overlap(first: tuple[float, float], second: tuple[float, float]) -> float:
    """Перекрытие диапазонов относительно меньшей длины."""
    shared = min(first[1], second[1]) - max(first[0], second[0])
    shortest = min(first[1] - first[0], second[1] - second[0])
    return shared / shortest if shortest > 0 else 0.0


def _midpoint(first: tuple[float, float], second: tuple[float, float]) -> float:
    return (max(first[0], second[0]) + min(first[1], second[1])) / 2


def _recesses(planes: list[_Plane]) -> tuple[MeshRecess, ...]:
    unique: dict[tuple[float, ...], MeshRecess] = {}
    # Стенки сравниваются только внутри одного направления нормали.
    by_direction: dict[tuple[float, ...], list[_Plane]] = {}
    for plane in planes:
        key = tuple(round(float(value), 2) for value in plane.direction)
        by_direction.setdefault(key, []).append(plane)
    for group in by_direction.values():
        for index, first in enumerate(group):
            for second in group[index + 1 :]:
                if first.sign == second.sign:
                    continue
                positive, negative = (
                    (first, second) if first.sign > 0 else (second, first)
                )
                gap = _facing_gap(positive, negative)
                if gap < _MIN_RECESS_WIDTH_MM:
                    continue
                if any(
                    _overlap(first_range, second_range) < _MIN_RECESS_OVERLAP_SHARE
                    for first_range, second_range in (
                        (first.u_range, second.u_range),
                        (first.v_range, second.v_range),
                    )
                ):
                    continue
                middle = (
                    _midpoint(first.u_range, second.u_range),
                    _midpoint(first.v_range, second.v_range),
                )
                along = (positive.offset + negative.offset) / 2
                center = (
                    middle[0] * first.basis_u
                    + middle[1] * first.basis_v
                    + along * first.direction
                )
                direction = _triple(first.direction)
                key = (
                    round(gap, 2),
                    *direction,
                    *(round(float(value), 1) for value in center),
                )
                unique.setdefault(
                    key,
                    MeshRecess(
                        width_mm=round(gap, 3),
                        normal=direction,
                        center=_triple(center),
                    ),
                )
    return tuple(unique.values())


def mesh_openings(mesh: trimesh.Trimesh) -> MeshOpenings:
    """Перепись полостей замкнутой сетки (объединённые вершины)."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    area = np.asarray(mesh.area_faces, dtype=np.float64)
    centers = vertices[faces].mean(axis=1)
    holes: list[MeshCavity] = []
    planes: list[_Plane] = []
    for component in _smooth_components(mesh):
        corners = vertices[faces[component]]
        component_normals = normals[component]
        component_area = area[component]
        eigen = _eigen(component_normals, component_area)
        if eigen is None:
            continue
        values, vectors = eigen
        top = float(values[2])
        if float(values[1]) > _ARC_EIGEN_RATIO * top:
            cavity = _cavity(corners, component_normals, component_area, vectors)
            if cavity is not None:
                holes.append(cavity)
            elif len(component) <= _MAX_MIXED_FACES:
                # Смешанная поверхность небольшой площади (паз со скруглёнными
                # торцами): плоские стенки ищутся внутри неё.
                planes.extend(
                    plane
                    for plane in _component_planes(
                        corners, component_normals, component_area, centers[component]
                    )
                )
            continue
        if float(values[1]) > _PLANE_EIGEN_RATIO * top:
            continue
        plane = _plane(corners, component_normals, component_area)
        if plane is not None:
            planes.append(plane)
    return MeshOpenings(holes=_merge_coaxial(holes), recesses=_recesses(planes))


def _component_planes(
    corners: FloatArray,
    normals: FloatArray,
    area: FloatArray,
    centers: FloatArray,
) -> list[_Plane]:
    labels = _plane_labels(normals, centers)
    planes = []
    for label in np.unique(labels):
        mask = labels == label
        plane = _plane(corners[mask], normals[mask], area[mask])
        if plane is not None:
            planes.append(plane)
    return planes


def stl_openings(data: bytes) -> MeshOpenings:
    """Перепись полостей по байтам STL (бинарный или ASCII)."""
    loaded = trimesh.load_mesh(io.BytesIO(data), file_type="stl")
    if isinstance(loaded, trimesh.Scene):
        loaded = loaded.dump(concatenate=True)
    mesh = trimesh.Trimesh(
        vertices=np.asarray(loaded.vertices, dtype=np.float64),
        faces=np.asarray(loaded.faces, dtype=np.int64),
        process=True,
    )
    return mesh_openings(mesh)


def _axis_distance(first: MeshCavity, second: MeshCavity) -> float:
    """Расстояние между осями двух полостей (0 — соосные)."""
    a = np.asarray(first.axis, dtype=np.float64)
    b = np.asarray(second.axis, dtype=np.float64)
    if abs(float(a @ b)) < 0.999:
        return math.inf
    delta = np.asarray(second.center, dtype=np.float64) - np.asarray(
        first.center, dtype=np.float64
    )
    return float(np.linalg.norm(delta - (delta @ a) * a))


def _merge_coaxial(holes: list[MeshCavity]) -> tuple[MeshCavity, ...]:
    """Стенка одного отверстия, разорванная пересечением с другой полостью,
    даёт несколько компонент с одной осью — это одна полость."""
    merged: list[MeshCavity] = []
    for hole in sorted(holes, key=lambda item: item.diameter_mm):
        same = next(
            (
                index
                for index, other in enumerate(merged)
                if abs(other.diameter_mm - hole.diameter_mm) <= _RADIUS_TOLERANCE_MM
                and _axis_distance(other, hole) <= _RADIUS_TOLERANCE_MM
            ),
            None,
        )
        if same is None:
            merged.append(hole)
            continue
        base = merged[same]
        merged[same] = MeshCavity(
            diameter_mm=base.diameter_mm,
            length_mm=round(base.length_mm + hole.length_mm, 3),
            axis=base.axis,
            center=base.center,
        )
    return tuple(merged)


def _size_tolerance(size: float) -> float:
    return max(_SIZE_TOLERANCE_MM, _SIZE_TOLERANCE_SHARE * size)


def _diameter_range(feature: HoleArrayFeature) -> tuple[float, float]:
    lower = feature.diameter - _size_tolerance(feature.diameter)
    upper = feature.diameter + _size_tolerance(feature.diameter)
    nominal = _THREAD_NOMINAL.match(feature.thread or "")
    if nominal is not None:
        # Под резьбу в модели бывает номинал и отверстие под метчик.
        thread = float(nominal[1])
        lower = min(lower, thread * _THREAD_TAP_DRILL_SHARE)
        upper = max(upper, thread + _size_tolerance(thread))
    return lower, upper


def _hole_label(feature: HoleArrayFeature) -> str:
    kind = "сквозные" if feature.is_through else f"гл. {feature.depth:g}"
    extras = f", {feature.thread}" if feature.thread else ""
    if feature.counterbore_diameter and feature.counterbore_depth:
        extras += (
            f", цек. Ø{feature.counterbore_diameter:g}"
            f"×{feature.counterbore_depth:g}"
        )
    return f"{feature.count}×Ø{feature.diameter:g} {kind} · {feature.tolerance}{extras}"


def _pocket_label(feature: RectPocketFeature) -> str:
    return (
        f"{feature.count}× {feature.length:g}×{feature.width:g}"
        f"×{feature.depth:g} · {feature.tolerance}"
    )


TemplateFeature = HoleArrayFeature | RectPocketFeature


def match_template_features(
    features: Sequence[TemplateFeature], openings: MeshOpenings
) -> list[TemplateElementMatchDTO]:
    """Статус каждого шаблонного элемента относительно геометрии модели.

    outside_model — полостей с объявленным размером в сетке нет: элемент
    исключается из расчёта; matched/partial — элемент в модели есть, число
    найденных полостей ограничивает объявленное количество.
    """
    matches: list[TemplateElementMatchDTO] = []
    for feature in features:
        if isinstance(feature, HoleArrayFeature):
            lower, upper = _diameter_range(feature)
            found = sum(lower <= hole.diameter_mm <= upper for hole in openings.holes)
            label = _hole_label(feature)
            kind = "HOLE_ARRAY"
            unit = "отверстий"
        else:
            targets = (feature.width, feature.length)
            found = sum(
                any(
                    abs(recess.width_mm - target) <= _size_tolerance(target)
                    for target in targets
                )
                for recess in openings.recesses
            )
            label = _pocket_label(feature)
            kind = "RECT_POCKET"
            unit = "выборок"
        if found == 0:
            status = "outside_model"
            note = (
                f"Шаблонный элемент «{label}» не найден в геометрии модели "
                "и исключён из расчёта."
            )
        elif found < feature.count:
            status = "partial"
            note = (
                f"В модели найдено {found} из {feature.count} {unit} "
                f"элемента «{label}» — расчёт по геометрии модели."
            )
        else:
            status = "matched"
            note = ""
        matches.append(
            TemplateElementMatchDTO(
                kind=kind,
                label=label,
                declared_count=feature.count,
                found_count=found,
                status=status,
                note=note,
            )
        )
    return matches
