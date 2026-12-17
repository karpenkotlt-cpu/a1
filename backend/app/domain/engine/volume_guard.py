"""Точный баланс стружки маршрута (Volumetric Delta Guard).

Булево ядро manifold3d: цилиндр-заготовка минус деталь даёт точное 3D-тело
припуска (Removal Volume); пересечение с радиально-осевыми зонами операций
в порядке маршрута — геометрически точный объём стружки каждого перехода.
Зоны вычитаются последовательно, поэтому сумма зон + остаток равна полному
съёму до кубического миллиметра (закон сохранения объёма стружки).

Для осевых деталей зоны включают кольца, смещённые цилиндры и пазы.
Для корпусных деталей зоны задаются профилями в собственных плоскостях.
Съём вне выделенных зон показывается как остаток либо относится к базовой
операции, указанной в маршруте.

Тяжёлые библиотеки (numpy/trimesh/manifold3d) импортируются лениво:
модуль остаётся чистым доменом без них, страж просто недоступен в
окружении без геометрического стека.
"""

from __future__ import annotations

import base64
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.domain.engine import geometry
from app.domain.engine.process_planner import (
    OP_BORING,
    OP_DRILLING,
    OP_FACE_GROOVING,
    OP_FACING,
    OP_GROOVING,
    OP_TURNING_ROUGH,
    PART_FAMILY_ROD,
    ProcessPlanResult,
    ProfileCut,
    RadialCut,
    RecognizedFeature,
    SlotCut,
    Triangle,
)

_CIRCLE_SEGMENTS = 256  # тесселяция цилиндров-зон: погрешность < 0,01%
_SANITY_TOLERANCE = 0.05  # расхождение булева съёма с модельным > 5% — сетка грязная
_ZONE_MIN_HEIGHT_MM = 0.1
# Страж информационный: горячее превью важнее точного баланса, поэтому
# булев цикл ограничен бюджетом wall-clock (между операциями; отдельная
# операция может его превысить, но цикл гарантированно завершается).
_BALANCE_TIME_BUDGET_S = 15.0
# Проверка прямого доступа к областям остатка по осям заготовки. Не уложившиеся
# в бюджет области остаются на проверку — остаток не теряется.
_ACCESS_TIME_BUDGET_S = 8.0
_CUT_DISPLAY_TRIANGLE_LIMIT = 200_000
_RESIDUAL_REGION_MIN_MM3 = 1.0
VOLUME_REPORT_DECIMALS = 1
# The three terms are independently rounded for the calculation report.
CLOSURE_TOLERANCE_MM3 = 1.5 / 10**VOLUME_REPORT_DECIMALS
RESIDUAL_TARGET_PCT = 0.5
RESIDUAL_REVIEW_PCT = 2.0
_ZERO_VOLUME_TOLERANCE_MM3 = 1e-6

VolumeAcceptanceStatus = Literal[
    "within_target",
    "technologist_confirmation_required",
    "review_required",
    "inconsistent",
    "unmeasured",
]


@dataclass(frozen=True)
class VolumeAssessment:
    status: VolumeAcceptanceStatus
    residual_ratio_pct: float | None = None
    closure_error_mm3: float | None = None


def assess_volume_balance(
    initial_mm3: float, accounted_mm3: float | None, residual_mm3: float | None
) -> VolumeAssessment:
    if accounted_mm3 is None or residual_mm3 is None:
        return VolumeAssessment("unmeasured")
    if any(
        not math.isfinite(v) or v < 0
        for v in (initial_mm3, accounted_mm3, residual_mm3)
    ):
        return VolumeAssessment("inconsistent")

    try:
        error = abs(math.fsum((-initial_mm3, accounted_mm3, residual_mm3)))
    except OverflowError:
        return VolumeAssessment("inconsistent")
    ratio = residual_mm3 / initial_mm3 * 100 if initial_mm3 > 0 else None
    if ratio is not None and not math.isfinite(ratio):
        return VolumeAssessment("inconsistent", closure_error_mm3=error)
    if error > CLOSURE_TOLERANCE_MM3 + _ZERO_VOLUME_TOLERANCE_MM3:
        return VolumeAssessment("inconsistent", ratio, error)
    if ratio is None:
        return VolumeAssessment(
            "within_target"
            if max(accounted_mm3, residual_mm3) <= _ZERO_VOLUME_TOLERANCE_MM3
            else "review_required",
            closure_error_mm3=error,
        )
    if ratio <= RESIDUAL_TARGET_PCT or math.isclose(ratio, RESIDUAL_TARGET_PCT):
        return VolumeAssessment("within_target", ratio, error)
    if ratio <= RESIDUAL_REVIEW_PCT or math.isclose(ratio, RESIDUAL_REVIEW_PCT):
        return VolumeAssessment("technologist_confirmation_required", ratio, error)
    return VolumeAssessment("review_required", ratio, error)


@dataclass(frozen=True)
class VolumeBalance:
    """Сверка закона сохранения стружки для готового маршрута."""

    exact_removed_mm3: float  # точный съём V_stock − V_part (булево)
    features_sum_mm3: float  # сумма модельных объёмов переходов
    residual_mm3: float  # точный остаток (чистовые/фрезерные доли, фаски)
    deviation_percent: float  # отклонение Σ моделей от точного съёма
    exact_volumes_mm3: tuple[float | None, ...]  # per-переход (None — остаточный)
    accounted_removal_mm3: float  # сумма булевых объёмов без переходов на проверку
    residual_z_range_mm: tuple[float, float] | None = None
    # Остаток, к которому инструмент приходит по прямой вдоль оси заготовки.
    # Для сеток без разметки STEP он относится к главной операции.
    accessible_residual_mm3: float = 0.0
    # Сумма компонент остатка меньше 1 мм³ — щели тесселяции на общих границах зон.
    noise_residual_mm3: float = 0.0
    selected_mesh: CutMesh | None = None


@dataclass(frozen=True)
class ResidualRegion:
    volume_mm3: float
    bounds_mm: tuple[tuple[float, float, float], tuple[float, float, float]]
    triangle_range: tuple[int, int]
    step_face_ids: tuple[int, ...] | None = None


@dataclass(frozen=True)
class CutMesh:
    vertices: str
    triangles: str
    volume_mm3: float
    regions: tuple[ResidualRegion, ...] = ()
    small_component_count: int = 0
    small_component_volume_mm3: float = 0.0


def _pack_cut_mesh(
    vertices: bytes,
    triangles: bytes,
    volume: float,
    regions: tuple[ResidualRegion, ...] = (),
    small_component_count: int = 0,
    small_component_volume_mm3: float = 0.0,
) -> CutMesh:
    return CutMesh(
        vertices=base64.b64encode(vertices).decode("ascii"),
        triangles=base64.b64encode(triangles).decode("ascii"),
        volume_mm3=round(volume, 1),
        regions=regions,
        small_component_count=small_component_count,
        small_component_volume_mm3=round(small_component_volume_mm3, 6),
    )


def _display_cut_mesh(chunk: Any, volume: float) -> CutMesh | None:
    if volume <= 0.0:
        return None
    import numpy as np

    display = chunk
    for tolerance in (0.01, 0.04, 0.12, 0.3):
        if display.num_tri() <= _CUT_DISPLAY_TRIANGLE_LIMIT:
            break
        simplified = chunk.simplify(tolerance)
        if not simplified.is_empty():
            display = simplified
    if display.num_tri() > _CUT_DISPLAY_TRIANGLE_LIMIT:
        return None
    mesh = display.to_mesh()
    return _pack_cut_mesh(
        np.asarray(mesh.vert_properties[:, :3], dtype="<f4").tobytes(),
        np.asarray(mesh.tri_verts, dtype="<u4").tobytes(),
        volume,
    )


def _residual_step_faces(mesh: Any, part_mesh_id: int) -> tuple[int, ...]:
    # Manifold's run offsets are offsets into the flattened triangle indices.
    # Only the back side of the original part bounds the material to remove.
    face_ids = mesh.face_id
    offsets = mesh.run_index
    return tuple(
        sorted(
            {
                face_id
                for index, original_id in enumerate(mesh.run_original_id)
                if original_id == part_mesh_id and mesh.backside(index)
                for face_id in face_ids[offsets[index] // 3 : offsets[index + 1] // 3]
                if face_id > 0
            }
        )
    )


def _display_residual_mesh(
    delta: Any, volume: float, part_mesh_id: int | None = None
) -> CutMesh | None:
    if volume <= 0 or delta.num_tri() > _CUT_DISPLAY_TRIANGLE_LIMIT:
        return _display_cut_mesh(delta, volume)
    import numpy as np

    try:
        components = sorted(
            ((float(part.volume()), part) for part in delta.decompose()),
            key=lambda item: (-item[0], tuple(item[1].bounding_box())),
        )
        if (
            not components
            or sum(part.num_tri() for _, part in components)
            > _CUT_DISPLAY_TRIANGLE_LIMIT
            or not math.isclose(
                math.fsum(size for size, _ in components), volume, abs_tol=0.05
            )
        ):
            return _display_cut_mesh(delta, volume)
        vertex_blocks = []
        triangle_blocks = []
        regions = []
        small_volumes = []
        vertex_offset = 0
        triangle_offset = 0
        for size, part in components:
            mesh = part.to_mesh()
            vertices = np.asarray(mesh.vert_properties[:, :3], dtype="<f4")
            triangles = np.asarray(mesh.tri_verts, dtype="<u4") + vertex_offset
            vertex_blocks.append(vertices.tobytes())
            triangle_blocks.append(triangles.tobytes())
            end = triangle_offset + len(triangles)
            if size >= _RESIDUAL_REGION_MIN_MM3:
                x0, y0, z0, x1, y1, z1 = (
                    round(float(v), 3) for v in part.bounding_box()
                )
                regions.append(
                    ResidualRegion(
                        volume_mm3=round(size, 3),
                        bounds_mm=((x0, y0, z0), (x1, y1, z1)),
                        triangle_range=(triangle_offset, end),
                        step_face_ids=(
                            _residual_step_faces(mesh, part_mesh_id)
                            if part_mesh_id is not None
                            else None
                        ),
                    )
                )
            else:
                small_volumes.append(size)
            vertex_offset += len(vertices)
            triangle_offset = end
        return _pack_cut_mesh(
            b"".join(vertex_blocks),
            b"".join(triangle_blocks),
            volume,
            tuple(regions),
            len(small_volumes),
            max(0.0, math.fsum(small_volumes)),
        )
    except Exception:  # noqa: BLE001 — сохраняем показ полного остатка
        return _display_cut_mesh(delta, volume)


def _zones_for_features(
    features: Sequence[RecognizedFeature], stock_d: float
) -> list[tuple[float, float, float, float] | None]:
    """Радиально-осевые зоны съёма переходов в порядке маршрута.

    Черновое точение — кольцо от предыдущего (бо́льшего) прохода установа
    либо от заготовки (проходы упорядочены по убыванию Ø); сверление —
    сплошной цилиндр; растачивание/выточки — кольцо от Ø границы; канавка —
    кольцо от соседней шейки до дна проточки. Чистовое и фрезерование —
    остаточные (зоны не определены).
    """
    zones: list[tuple[float, float, float, float] | None] = []
    prev_rough: dict[int, float] = {}
    for f in features:
        if f.operation_code == OP_FACING:
            r_in = (f.inner_diameter_mm or 0.0) / 2.0
            zones.append((r_in, stock_d / 2.0, f.z_start_mm, f.z_end_mm))
        elif f.operation_code == OP_TURNING_ROUGH:
            r_out = prev_rough.get(f.setup_number, stock_d / 2.0)
            r_in = f.diameter_mm / 2.0
            prev_rough[f.setup_number] = r_in
            zones.append((r_in, r_out, f.z_start_mm, f.z_end_mm))
        elif f.operation_code == OP_GROOVING:
            # Канавка: кольцо от Ø соседней шейки (d_from) до дна канавки
            zones.append(
                (
                    f.diameter_mm / 2.0,
                    (f.d_from_mm or stock_d) / 2.0,
                    f.z_start_mm,
                    f.z_end_mm,
                )
            )
        elif f.operation_code == OP_DRILLING:
            zones.append((0.0, f.diameter_mm / 2.0, f.z_start_mm, f.z_end_mm))
        elif f.operation_code in (OP_BORING, OP_FACE_GROOVING):
            zones.append(
                (
                    f.inner_diameter_mm / 2.0,
                    f.diameter_mm / 2.0,
                    f.z_start_mm,
                    f.z_end_mm,
                )
            )
        else:
            zones.append(None)
    return zones


def calibrate_feature_volumes(
    model_volumes: Sequence[float],
    exact_volumes: Sequence[float | None],
    residual_mm3: float = 0.0,
) -> list[float]:
    """Use available disjoint intersections and preserve other estimates."""
    if len(model_volumes) != len(exact_volumes):
        return [round(v, 1) for v in model_volumes]
    return [
        round(float(e), 1) if e is not None else round(m, 1)
        for m, e in zip(model_volumes, exact_volumes, strict=True)
    ]


def rod_axis_off_z(extents_mm: Sequence[float]) -> bool:
    """True — тело вращения лежит осью не вдоль Z (инцидент «червяк вдоль X»).

    Дискриминация по поперечной паре габаритов (см.
    geometry.rotation_axis_by_extents): у корректной осевой детали
    (вал X≈Y≪Z или колесо X≈Y>Z) равны X и Y; у лежащей — равны Y≈Z (ось
    вдоль X) либо X≈Z (ось вдоль Y). Планы и заготовка-цилиндр строятся
    вдоль Z, поэтому для лежащей детали зоны бессмысленны, а булев цикл
    баланса раздувается суперлинейно (0.01 c → 53 c на переход и далее).
    Неопределимый случай (все габариты различны) — False: пусть решает
    бюджет времени.
    """
    return geometry.rotation_axis_by_extents(extents_mm) != "z"


_AXIS_DIRECTIONS = (
    (0.0, 0.0, 1.0),
    (0.0, 0.0, -1.0),
    (1.0, 0.0, 0.0),
    (-1.0, 0.0, 0.0),
    (0.0, 1.0, 0.0),
    (0.0, -1.0, 0.0),
)
# Грань входит в тень, когда её нормаль заметно наклонена к направлению
# инструмента: почти параллельные грани дают вырожденные слои при экструзии.
_SHADOW_MIN_COSINE = 0.02
# Запас вокруг габарита тела остатка, из которого собираются грани его тени.
_SHADOW_MARGIN_MM = 0.5
# Тень крупнее этой сетки обрезается коробкой вокруг тела.
_SHADOW_CLIP_TRIANGLES = 2000
# Доля тела, меньше которой остаток тела считается ничтожным.
_NEGLIGIBLE_REST_SHARE = 0.01


def _face_groups(faces: Any, np: Any) -> Any:
    """Метка компоненты связности для каждой вершины сетки.

    Сцепление меток через рёбра и сжатие путей на одном numpy: разбиение
    линейно по рёбрам и не зависит от числа тел, поэтому мельчайшие щели
    остатка не мешают.
    """
    parent = np.arange(int(faces.max()) + 1)
    edges = np.sort(
        np.vstack((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]])), axis=1
    )
    a, b = edges[:, 0], edges[:, 1]
    while True:
        merged = parent.copy()
        np.minimum.at(merged, a, parent[b])
        np.minimum.at(merged, b, parent[a])
        while True:
            jumped = merged[merged]
            if np.array_equal(jumped, merged):
                break
            merged = jumped
        if np.array_equal(merged, parent):
            return parent
        parent = merged


def _residual_bodies(
    delta: Any, *, np: Any, Manifold: Any, Mesh: Any
) -> tuple[Any, float]:
    """Тела остатка от 1 мм³ (объём, тело) и суммарный объём более мелких компонент."""
    mesh = delta.to_mesh()
    vertices = np.asarray(mesh.vert_properties[:, :3], dtype=np.float64)
    faces = np.asarray(mesh.tri_verts)
    labels = _face_groups(faces, np)[faces[:, 0]]
    _, groups = np.unique(labels, return_inverse=True)
    corners = vertices[faces]
    signed = (
        np.einsum("ij,ij->i", corners[:, 0], np.cross(corners[:, 1], corners[:, 2]))
        / 6.0
    )
    sizes = np.bincount(groups, weights=signed)
    small = float(sizes[(sizes > 0.0) & (sizes < _RESIDUAL_REGION_MIN_MM3)].sum())
    bodies = []
    for label in np.flatnonzero(sizes >= _RESIDUAL_REGION_MIN_MM3):
        used, remapped = np.unique(faces[groups == label], return_inverse=True)
        bodies.append(
            (
                float(sizes[label]),
                Manifold(Mesh(vertices[used], remapped.reshape(-1, 3))),
            )
        )
    bodies.sort(key=lambda item: -item[0])
    return bodies, small


def _accessible_residual(
    delta: Any, part: Any, *, sweep_mesh: Any
) -> tuple[float, float]:
    """Остаток с прямым доступом по осям и численный шум, мм³.

    Тень тела остатка по направлению — экструзия обращённых к инструменту
    граней детали над этим телом до его дальней стороны. Точка остатка
    доступна, если она лежит вне тени хотя бы по одному из шести направлений
    осей: инструмент трёхосевого станка приходит к ней по прямой снаружи
    заготовки. Замкнутая полость остаётся во всех тенях и уходит на проверку
    технолога. Тень строится локально для каждого тела: глобальная тень
    сложной детали самопересекается и булевы операции с ней занимают минуты.
    """

    import manifold3d
    import numpy as np
    from manifold3d import Manifold, Mesh

    bodies, noise = _residual_bodies(delta, np=np, Manifold=Manifold, Mesh=Mesh)
    # Тень отбрасывает только внешняя оболочка: граней замкнутых полостей
    # инструмент не видит.
    outer = [body for body in part.decompose() if float(body.volume()) > 0.0]
    mesh = (
        outer[0]
        if len(outer) == 1
        else Manifold.batch_boolean(outer, manifold3d.OpType.Add)
    ).to_mesh()
    vertices = np.asarray(mesh.vert_properties[:, :3], dtype=np.float64)
    faces = np.asarray(mesh.tri_verts)
    corners = vertices[faces]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    lengths = np.linalg.norm(normals, axis=1)

    def shadow(values: tuple[float, float, float], bounds: Any) -> Any | None:
        direction = np.asarray(values)
        axis = int(np.flatnonzero(direction)[0])
        back = -direction
        selected = (normals @ direction) > _SHADOW_MIN_COSINE * lengths
        for other in range(3):
            if other != axis:
                selected &= (
                    corners[:, :, other] >= bounds[other] - _SHADOW_MARGIN_MM
                ).any(axis=1) & (
                    corners[:, :, other] <= bounds[other + 3] + _SHADOW_MARGIN_MM
                ).any(axis=1)
        if direction[axis] > 0:
            # Инструмент приходит со стороны положительной оси.
            target = float(bounds[axis]) - 0.02
            selected &= (corners[:, :, axis] >= bounds[axis] - _SHADOW_MARGIN_MM).any(
                axis=1
            )
        else:
            target = float(bounds[axis + 3]) + 0.02
            selected &= (
                corners[:, :, axis] <= bounds[axis + 3] + _SHADOW_MARGIN_MM
            ).any(axis=1)
        if not selected.any():
            return None
        # Наклонная грань может пересекать дальнюю сторону тела: тень тянется
        # за самую дальнюю вершину выбранных граней.
        reached = corners[selected][:, :, axis]
        target = (
            min(target, float(reached.min()))
            if direction[axis] > 0
            else max(target, float(reached.max()))
        )
        top, triangles = sweep_mesh(
            vertices, faces[selected], back, target * float(back[axis])
        )
        # Экструзия идёт против нормалей грани: намотку разворачиваем.
        region = Manifold(Mesh(top, triangles[:, ::-1]))
        if region.is_empty() or float(region.volume()) <= 0.0:
            return None
        if region.num_tri() > _SHADOW_CLIP_TRIANGLES:
            # Тень криволинейных граней самопересекается: вокруг тела хватает
            # её части в коробке габарита, операции с малым телом быстрее.
            lo = (bounds[0], bounds[1], bounds[2])
            extent = (
                bounds[3] - bounds[0],
                bounds[4] - bounds[1],
                bounds[5] - bounds[2],
            )
            box = Manifold.cube(
                [value + 2.0 * _SHADOW_MARGIN_MM for value in extent]
            ).translate(tuple(value - _SHADOW_MARGIN_MM for value in lo))
            region = Manifold.batch_boolean([region, box], manifold3d.OpType.Intersect)
            if region.is_empty():
                return None
        return region

    deadline = time.monotonic() + _ACCESS_TIME_BUDGET_S
    accessible = 0.0
    for size, body in bodies:
        rest = body
        # Ничтожная доля тела остаётся в остатке: проверка остальных
        # направлений стоит минут, а на баланс не влияет.
        negligible = max(_RESIDUAL_REGION_MIN_MM3, size * _NEGLIGIBLE_REST_SHARE)
        for values in _AXIS_DIRECTIONS:
            rest_volume = float(rest.volume())
            if rest_volume <= negligible:
                break
            if time.monotonic() > deadline:
                # Непроверенное остаётся в остатке на проверку технолога.
                break
            region = shadow(values, rest.bounding_box())
            if region is None:
                accessible += rest_volume
                break
            free = Manifold.batch_boolean([rest, region], manifold3d.OpType.Subtract)
            freed = min(max(0.0, float(free.volume())), rest_volume)
            accessible += freed
            if freed >= rest_volume - 1e-6:
                break
            rest = Manifold.batch_boolean([rest, region], manifold3d.OpType.Intersect)
    return accessible, noise


def compute_volume_balance(
    triangles: Sequence[Triangle],
    plan: ProcessPlanResult,
    *,
    mesh_step_order: int | None = None,
    step_face_ranges: Sequence[tuple[int, int, int]] = (),
) -> VolumeBalance | None:
    """Точный по-переходный баланс стружки; None — страж неприменим.

    Тела вращения: цилиндр-заготовка + радиально-осевые зоны переходов
    (точные по-переходные объёмы + остаток). Плиты: заготовка-параллелепипед
    по stock_box_mm и явные зоны. residual_step_order относит оставшийся
    съём к базовой операции после вычитания всех отдельных зон.

    Отказ (None): нет заготовки в плане, незамкнутая сетка, отсутствие
    геометрического стека или расхождение булева съёма с модельным —
    маршрут и смета работают как раньше, страж строго информационный.
    Отказываются и лежащие (ось не вдоль Z) тела вращения, и расчёты,
    не уложившиеся в бюджет _BALANCE_TIME_BUDGET_S: без этого один
    запрос превью способен заморозить API (C-ядро держит GIL).
    """
    if not plan.features:
        return None
    is_rod = plan.part_family == PART_FAMILY_ROD
    if is_rod:
        if not plan.stock_diameter_mm or not plan.stock_length_mm:
            return None
    elif plan.stock_box_mm is None:
        return None
    try:
        import manifold3d
        import numpy as np
        import trimesh
        from manifold3d import Manifold, Mesh

        from app.domain.engine.surface_sweep import sweep_mesh
    except ImportError:
        return None

    try:
        manifold3d.set_circular_segments(_CIRCLE_SEGMENTS)
        verts = np.array([v for _, tv in triangles for v in tv], dtype=np.float64)
        faces = np.arange(len(verts), dtype=np.int64).reshape(-1, 3)
        mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
        needs_repair = not mesh.is_watertight
        if needs_repair:
            trimesh.repair.fill_holes(mesh)
            trimesh.repair.fix_winding(mesh)  # type: ignore[no-untyped-call]
        if not mesh.is_watertight or mesh.volume <= 0.0:
            return None
        bounds_min = mesh.bounds[0]
        extents = mesh.extents
        z_min = float(bounds_min[2])
        if is_rod and rod_axis_off_z(extents):
            # План/заготовка построены вдоль Z (контракт распознавания):
            # для лежащей детали кольца зон бессмысленны, а цикл ниже
            # раздувается суперлинейно — см. rod_axis_off_z.
            return None

        def _boolean(items: list[Any], op: Any) -> Any:
            return Manifold.batch_boolean(items, op)

        def _cylinder(height: float, radius: float) -> Any:
            return Manifold.cylinder(height, radius)

        def _volume(body: Any) -> float:
            return float(body.volume())

        def _cut_body(cut: RadialCut | SlotCut | ProfileCut) -> Any:
            height = max(cut.z_max_mm - cut.z_min_mm, _ZONE_MIN_HEIGHT_MM)
            if isinstance(cut, ProfileCut):
                section = manifold3d.CrossSection(
                    [
                        np.asarray(loop, dtype=np.float64)
                        for loop in (cut.profile_xy, *cut.holes_xy)
                    ],
                    manifold3d.FillRule.EvenOdd,
                )
                body = Manifold.extrude(section, height).translate((0, 0, cut.z_min_mm))
                if cut.frame is not None:
                    frame = cut.frame
                    body = body.transform(
                        np.column_stack((frame.u, frame.v, frame.normal, frame.origin))
                    )
                return body
            if isinstance(cut, SlotCut):
                return (
                    Manifold.cube([cut.radius_mm, cut.width_mm, height])
                    .translate((0.0, -cut.width_mm / 2, 0.0))
                    .rotate((0.0, 0.0, math.degrees(cut.angle_rad)))
                    .translate((cut.x_mm, cut.y_mm, cut.z_min_mm))
                )
            region = _cylinder(height, cut.r_outer_mm)
            if cut.r_inner_mm > 1e-6:
                region = _boolean(
                    [region, _cylinder(height, cut.r_inner_mm)],
                    manifold3d.OpType.Subtract,
                )
            return region.translate((cut.x_mm, cut.y_mm, cut.z_min_mm))

        vertices = np.asarray(mesh.vertices, dtype=np.float32)
        indices = np.asarray(mesh.faces, dtype=np.uint32)
        part_mesh_id = None
        part = None
        if step_face_ranges and not needs_repair and len(indices) == len(triangles):
            # Trimesh's default processing merges vertices in place and keeps
            # face order. Repairs can add faces, invalidating the STEP mapping.
            ids = np.empty(len(indices), dtype=np.uint32)
            end = 0
            for face_id, first, last in sorted(
                step_face_ranges, key=lambda span: span[1]
            ):
                if (
                    not 0 < face_id <= np.iinfo(np.uint32).max
                    or first != end
                    or not first < last <= len(indices)
                ):
                    break
                ids[first:last] = face_id
                end = last
            else:
                if end == len(indices):
                    source_id = Manifold.reserve_ids(1)
                    tagged_mesh = Mesh(
                        vertices,
                        indices,
                        run_index=np.asarray([0, indices.size], dtype=np.uint32),
                        run_original_id=np.asarray([source_id], dtype=np.uint32),
                        face_id=ids,
                    )
                    candidate = Manifold(tagged_mesh)
                    if candidate.status() == manifold3d.Error.NoError:
                        part = candidate
                        part_mesh_id = source_id
        if part is None:
            part = Manifold(Mesh(vertices, indices))
        if _volume(part) <= 0.0:
            return None
        if is_rod:
            assert plan.stock_diameter_mm and plan.stock_length_mm
            # Заготовка центрирована по детали: торцевой припуск делится
            # поровну (зоны подрезки строятся от тех же границ)
            pad_z = max((float(plan.stock_length_mm) - float(extents[2])) / 2.0, 0.0)
            stock_start = plan.stock_z_start_mm
            stock = _cylinder(
                float(plan.stock_length_mm), float(plan.stock_diameter_mm) / 2.0
            ).translate(
                (
                    *plan.stock_center_xy,
                    stock_start if stock_start is not None else z_min - pad_z,
                )
            )
        else:
            # Плита: параллелепипед с равномерными припусками вокруг bbox
            assert plan.stock_box_mm is not None
            stock_l, stock_w, stock_h = (float(v) for v in plan.stock_box_mm)
            pad_x = max((stock_l - float(extents[0])) / 2.0, 0.0)
            pad_y = max((stock_w - float(extents[1])) / 2.0, 0.0)
            pad_z = max((stock_h - float(extents[2])) / 2.0, 0.0)
            stock_center = mesh.bounds.mean(axis=0)
            stock_size = np.asarray((stock_l, stock_w, stock_h))
            stock = Manifold.cube([stock_l, stock_w, stock_h]).translate(
                (
                    float(bounds_min[0]) - pad_x,
                    float(bounds_min[1]) - pad_y,
                    z_min - pad_z,
                )
            )
        delta = _boolean([stock, part], manifold3d.OpType.Subtract)
        exact_removed = _volume(delta)
        if exact_removed <= 0.0:
            return None
        if abs(exact_removed - plan.removed_volume_mm3) > _SANITY_TOLERANCE * max(
            plan.removed_volume_mm3, 1.0
        ):
            return None
        remaining_volume = exact_removed

        zones = (
            _zones_for_features(plan.features, float(plan.stock_diameter_mm or 0.0))
            if is_rod
            else [None] * len(plan.features)
        )
        deadline = time.monotonic() + _BALANCE_TIME_BUDGET_S
        exact: list[float | None] = [None] * len(plan.features)
        selected_mesh = None

        indexes = list(range(len(plan.features)))
        # Reserve holes, slots and recesses before distributing the rest
        # among exterior passes, independently of shop route ordering.
        if not is_rod:
            indexes = sorted(
                indexes,
                key=lambda i: (
                    plan.features[i].milling_direction is not None
                    or plan.features[i].outside_profile
                    or plan.features[i].operation_code == "open_milling"
                ),
            )
        for index in indexes:
            feature, zone = plan.features[index], zones[index]
            if time.monotonic() > deadline:
                # Сложность дельты растёт с каждым вычитанием: на патологических
                # планах время перехода растёт суперлинейно. Страж информационный —
                # вовремя выйти дешевле, чем заморозить превью.
                return None
            if feature.operation_code == "wall_milling":
                # This pass measures the finished wall. Its rough stock
                # belongs to the preceding regions.
                exact[index] = 0.0
                continue
            if feature.cut_zones:
                bodies = [_cut_body(cut) for cut in feature.cut_zones]
                region = _boolean(bodies, manifold3d.OpType.Add)
                if feature.outside_profile:
                    region = _boolean([stock, region], manifold3d.OpType.Subtract)
            elif feature.milling_direction is not None and not is_rod:
                direction = np.asarray(feature.milling_direction, dtype=np.float64)
                stop = float(
                    stock_center @ direction + np.abs(direction) @ stock_size / 2
                )
                face_ids = [
                    i for start, end in feature.face_ranges for i in range(start, end)
                ]
                vertices, sweep = sweep_mesh(
                    np.asarray(mesh.vertices),
                    np.asarray(mesh.faces[face_ids]),
                    direction,
                    stop + 0.02,
                )
                region = Manifold(Mesh(vertices, sweep))
                if region.is_empty():
                    continue
            elif zone is not None:
                r_in, r_out, z_lo, z_hi = zone
                region = _cut_body(RadialCut(0.0, 0.0, z_lo, z_hi, r_in, r_out))
            else:
                continue
            if not is_rod:
                # The actual difference of the two remaining stocks is the
                # charged volume. Re-intersecting two tessellated solids can
                # introduce rounding gaps when tall sweeps share a boundary.
                after = _boolean([delta, region], manifold3d.OpType.Subtract)
                after_volume = _volume(after)
                volume = max(0.0, remaining_volume - after_volume)
                if volume > 0.0:
                    if feature.step_order == mesh_step_order:
                        chunk = _boolean([delta, region], manifold3d.OpType.Intersect)
                        selected_mesh = _display_cut_mesh(chunk, volume)
                    delta = after
                    remaining_volume = after_volume
            else:
                chunk = _boolean([region, delta], manifold3d.OpType.Intersect)
                volume = _volume(chunk)
                if volume > 0.0:
                    delta = _boolean([delta, chunk], manifold3d.OpType.Subtract)
                    if feature.step_order == mesh_step_order:
                        selected_mesh = _display_cut_mesh(chunk, volume)
            exact[index] = volume
        residual = _volume(delta) if is_rod else remaining_volume
        accessible = 0.0
        noise = 0.0
        if (
            not is_rod
            and part_mesh_id is None
            and mesh_step_order is None
            and remaining_volume >= _RESIDUAL_REGION_MIN_MM3
        ):
            # Остаток сетки без разметки STEP: материал, к которому инструмент
            # приходит по оси, снимается главной операцией. Для STEP порядок
            # подтверждения остатка технологом не меняется.
            try:
                accessible, noise = _accessible_residual(
                    delta, part, sweep_mesh=sweep_mesh
                )
            except Exception:  # noqa: BLE001 — остаток остаётся на проверку
                accessible, noise = 0.0, 0.0
            accessible = min(accessible, remaining_volume)
        features_sum = math.fsum(f.volume_mm3 for f in plan.features)
        if plan.residual_step_order is not None:
            index = next(
                i
                for i, f in enumerate(plan.features)
                if f.step_order == plan.residual_step_order
            )
            exact[index] = residual
            if plan.residual_step_order == mesh_step_order:
                selected_mesh = (
                    _display_residual_mesh(delta, residual, part_mesh_id)
                    if not is_rod and plan.features[index].operation_code == "review"
                    else _display_cut_mesh(delta, residual)
                )
            features_sum = math.fsum(v for v in exact if v is not None)
            if plan.features[index].operation_code == "review":
                features_sum -= residual
            else:
                residual = 0.0
        residual_z = None
        if residual >= 1 and plan.mesh_face_count is not None:
            bounds = delta.bounding_box()
            residual_z = (round(float(bounds[2]), 2), round(float(bounds[5]), 2))
        deviation = (
            (features_sum - exact_removed) / exact_removed * 100.0
            if exact_removed > 0.0
            else 0.0
        )
        accounted = math.fsum(
            volume
            for feature, volume in zip(plan.features, exact, strict=True)
            if volume is not None and feature.operation_code != "review"
        )
        return VolumeBalance(
            exact_removed_mm3=round(exact_removed, VOLUME_REPORT_DECIMALS),
            features_sum_mm3=round(features_sum, VOLUME_REPORT_DECIMALS),
            residual_mm3=round(residual, VOLUME_REPORT_DECIMALS),
            deviation_percent=round(deviation, 2),
            exact_volumes_mm3=tuple(
                None if v is None else round(v, VOLUME_REPORT_DECIMALS) for v in exact
            ),
            accounted_removal_mm3=round(accounted, VOLUME_REPORT_DECIMALS),
            residual_z_range_mm=residual_z,
            accessible_residual_mm3=round(accessible, VOLUME_REPORT_DECIMALS),
            noise_residual_mm3=round(noise, 3),
            selected_mesh=selected_mesh,
        )
    except Exception:  # noqa: BLE001 — страж информационный, маршрут важнее
        return None
