"""Общий технологический маршрут для превью и сметы модели."""

import contextlib
import hashlib
import logging
import math
from collections import OrderedDict, defaultdict
from concurrent.futures import Future
from dataclasses import dataclass, replace
from functools import lru_cache, partial
from secrets import token_bytes
from threading import Lock
from typing import Literal

from pydantic import BaseModel

from app.db.models.enums import CoefficientType
from app.domain.dto.calculation import DEFAULT_MODEL_ALLOWANCE_MM
from app.domain.dto.recognition import RecognitionSource, StepHoleChoice
from app.domain.dto.route import (
    ResourceAssessment,
    ResourceCandidate,
    RouteDeclarations,
)
from app.domain.dto.time_norms import TimeSourceDTO
from app.domain.engine import (
    axial_route,
    prismatic_route,
    process_planner,
    route_geometry,
    threaded_turning,
    volume_guard,
)
from app.domain.engine.costing import RouteCostZone, RouteDrilling
from app.domain.engine.feature_pipeline import (
    MORPHOLOGY_MILLING,
    MORPHOLOGY_TURNING,
    detect_morphology,
)
from app.domain.engine.geometry import RoundStock, stock_box_dimensions
from app.domain.engine.prismatic_surfaces import (
    FACE_MILLING,
    MIN_SURFACE_MM2,
    OPEN_MILLING,
    PROFILE_MILLING,
    REVIEW_STEP,
    SURFACE_MILLING,
    WALL_MILLING,
)
from app.domain.engine.process_planner import (
    GearParameters,
    OperationRequirements,
    ProcessPlanResult,
    ProfileCut,
    RadialCut,
    SlotCut,
    Triangle,
)
from app.domain.engine.route_resources import (
    CenterCapability,
    assess_operation,
    check_shared_setup,
)
from app.domain.engine.scad_metrics import MeshMeasurements
from app.domain.engine.threaded_turning import CadThread
from app.domain.engine.volume_guard import CutMesh, VolumeBalance
from app.repositories.uow import UnitOfWork
from app.services.master_data_service import MasterDataService
from app.services.nsi_cache import nsi_cached_async

logger = logging.getLogger(__name__)

GEAR_COST_CODE = "GEAR_HOBBING"
HOLE_MILLING = "hole_milling"
_PROCESS_COSTS = {
    "sawing": ("SAW_CUT", "Отрезка заготовки"),
    "pilot_drilling": ("DRILL_CNC_PILOT", "Предсверление под расточку"),
    "boring": ("TURN_CNC_INT", "Расточка"),
    "drilling": ("DRILL_CNC", "Сверление"),
    "keyway": ("KEYWAY_CUT", "Обработка шпоночного паза"),
    "gear_cutting": (GEAR_COST_CODE, "Зубонарезание"),
}
_MILLING_BANDS = (
    (16.5, "MILL_CNC_D16", 16.0),
    (8.5, "MILL_CNC_D10", 10.0),
    (4.5, "MILL_CNC_D5", 5.0),
    (2.1, "MILL_CNC_D3", 3.0),
)
# Открытую плоскость с таким запасом свободного места обрабатывает только
# торцевая фреза: норма Q операции MILL_CNC_FACE задана для фрез D50–63.
FACE_MILL_MIN_CLEARANCE_MM = 50.0
FACE_MILL_MIN_DIAMETER_MM = 50.0
# Ширина зоны приходит из сетки с погрешностью измерения меньше 0,01 мм.
_BAND_TOLERANCE_MM = 1e-6
_DIMENSION_DECIMALS = 6
# Зона глубже заготовки на этот допуск идёт насквозь.
_THROUGH_TOLERANCE_MM = 0.05
_gear_lock = Lock()
_prismatic_lock = Lock()
_cut_lock = Lock()
_cut_secret = token_bytes(32)
_CUT_SOURCE_LIMIT_BYTES = 64 * 1024 * 1024
_CUT_MESH_LIMIT_BYTES = 16 * 1024 * 1024
_CUT_MESH_MAX_ENTRIES = 24


@dataclass(frozen=True)
class CutSource:
    stl: bytes
    plan: ProcessPlanResult
    axis: Literal["x", "y"] | None
    step_face_ranges: tuple[tuple[int, int, int], ...]


_cut_sources: OrderedDict[str, CutSource] = OrderedDict()
_cut_meshes: OrderedDict[tuple[str, int], CutMesh] = OrderedDict()
_cut_builds: dict[tuple[str, int], Future[CutMesh | None]] = {}


def register_cut_source(
    stl: bytes,
    plan: ProcessPlanResult,
    axis: Literal["x", "y"] | None,
    balance: VolumeBalance | None,
    *,
    step_source: RecognitionSource | None = None,
) -> str | None:
    if balance is None or not any(balance.exact_volumes_mm3):
        return None
    if len(stl) > _CUT_SOURCE_LIMIT_BYTES:
        return None
    step_face_ranges = (
        tuple(step_source.face_triangle_ranges)
        if step_source is not None
        and step_source.format == "step"
        and step_source.mesh_sha256 == hashlib.sha256(stl).hexdigest()
        else ()
    )
    digest = hashlib.blake2b(key=_cut_secret, digest_size=16)
    digest.update(stl)
    digest.update(repr((plan, axis, step_face_ranges)).encode("utf-8"))
    ref = digest.hexdigest()
    with _cut_lock:
        _cut_sources[ref] = CutSource(stl, plan, axis, step_face_ranges)
        _cut_sources.move_to_end(ref)
        while len(_cut_sources) > 24 or (
            sum(len(item.stl) for item in _cut_sources.values())
            > _CUT_SOURCE_LIMIT_BYTES
        ):
            evicted, _ = _cut_sources.popitem(last=False)
            for key in list(_cut_meshes):
                if key[0] == evicted:
                    del _cut_meshes[key]
    return ref


def _build_cut_mesh(
    source: CutSource, feature: process_planner.RecognizedFeature
) -> CutMesh | None:
    triangles = process_planner.parse_stl_triangles(source.stl)
    if source.axis is not None:
        triangles = route_geometry.rotate_to_z_axis(triangles, source.axis)
    balance = volume_guard.compute_volume_balance(
        triangles,
        source.plan,
        mesh_step_order=feature.step_order,
        step_face_ranges=(
            source.step_face_ranges if feature.operation_code == "review" else ()
        ),
    )
    return balance.selected_mesh if balance is not None else None


def _remember_cut_mesh(key: tuple[str, int], mesh: CutMesh) -> None:
    if len(mesh.vertices) + len(mesh.triangles) > _CUT_MESH_LIMIT_BYTES:
        return
    _cut_meshes[key] = mesh
    _cut_meshes.move_to_end(key)
    while len(_cut_meshes) > _CUT_MESH_MAX_ENTRIES or (
        sum(len(item.vertices) + len(item.triangles) for item in _cut_meshes.values())
        > _CUT_MESH_LIMIT_BYTES
    ):
        _cut_meshes.popitem(last=False)


def route_cut_mesh(ref: str, step_order: int) -> CutMesh | None:
    key = (ref, step_order)
    with _cut_lock:
        source = _cut_sources.get(ref)
        if source is None:
            raise KeyError(ref)
        _cut_sources.move_to_end(ref)
        cached = _cut_meshes.get(key)
        if cached is not None:
            _cut_meshes.move_to_end(key)
            return cached
        feature = next(
            (step for step in source.plan.features if step.step_order == step_order),
            None,
        )
        if feature is None:
            return None
        pending = _cut_builds.get(key)
        owns_build = pending is None
        if pending is None:
            pending = Future()
            _cut_builds[key] = pending
    if not owns_build:
        return pending.result()

    try:
        mesh = _build_cut_mesh(source, feature)
        if mesh is not None:
            with _cut_lock:
                if ref in _cut_sources:
                    _remember_cut_mesh(key, mesh)
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    else:
        pending.set_result(mesh)
        return mesh
    finally:
        with _cut_lock:
            _cut_builds.pop(key, None)


@dataclass(frozen=True)
class GearAnalysis:
    geometry: route_geometry.AxialGeometry
    axis: Literal["x", "y"] | None
    balance: VolumeBalance | None
    zones: tuple[RouteCostZone, ...]
    turning_setups: int


@dataclass(frozen=True)
class PrismaticAnalysis:
    plan: ProcessPlanResult
    balance: VolumeBalance | None
    zones: tuple[RouteCostZone, ...]
    face_step_ids: tuple[str, ...] = ()


def _main_face_step(step: process_planner.RecognizedFeature) -> bool:
    return (
        step.operation_code == FACE_MILLING
        and (step.tool_clearance_mm or 0) >= FACE_MILL_MIN_CLEARANCE_MM
    )


def _milling_band(width: float) -> tuple[str, float | None] | None:
    """Операция и номинальный диаметр фрезы для зоны шириной ``width``."""
    for limit, code, diameter in _MILLING_BANDS:
        if width >= max(limit, diameter) - _BAND_TOLERANCE_MM:
            return code, diameter
    # Уже 3 мм: подойдёт любая фреза не шире зоны, номинал не задан.
    if width >= _MILLING_BANDS[-1][0] - _BAND_TOLERANCE_MM:
        return _MILLING_BANDS[-1][1], None
    return None


def _milling_width(step: process_planner.RecognizedFeature) -> float:
    if step.operation_code == HOLE_MILLING:
        return round(step.diameter_mm, _DIMENSION_DECIMALS)
    cut = step.cut_zones[0] if step.cut_zones else None
    return round(
        step.tool_clearance_mm or (cut.width_mm if isinstance(cut, ProfileCut) else 0),
        _DIMENSION_DECIMALS,
    )


def _axis_normal(cut: ProfileCut) -> tuple[float, float, float] | None:
    """Направление оси инструмента зоны, если оно совпадает с осью заготовки."""
    normal = cut.frame.normal if cut.frame is not None else (0.0, 0.0, 1.0)
    axis = next(
        (index for index in range(3) if abs(abs(normal[index]) - 1.0) < 1e-6),
        None,
    )
    if axis is None:
        return None
    sign = 1.0 if normal[axis] > 0 else -1.0
    if axis == 0:
        return (sign, 0.0, 0.0)
    if axis == 1:
        return (0.0, sign, 0.0)
    return (0.0, 0.0, sign)


def access_normals(plan: ProcessPlanResult) -> frozenset[tuple[float, float, float]]:
    """Направления осей инструмента всех зон маршрута вдоль осей заготовки."""
    return frozenset(
        normal
        for step in plan.features
        for cut in step.cut_zones
        if isinstance(cut, ProfileCut) and (normal := _axis_normal(cut)) is not None
    )


def _tool_reach(
    step: process_planner.RecognizedFeature,
    stock: tuple[float, float, float],
    normals: frozenset[tuple[float, float, float]],
) -> tuple[float, bool]:
    """Глубина зоны по оси инструмента и признак обработки с двух сторон.

    Зона, которая длиннее заготовки по оси инструмента, идёт насквозь. Если в
    маршруте есть установ с обратной стороны, каждую половину снимают со своей
    стороны и вылет инструмента вдвое меньше.
    """
    deepest = max(
        (
            (cut.z_max_mm - cut.z_min_mm, cut)
            for cut in step.cut_zones
            if isinstance(cut, ProfileCut)
        ),
        key=lambda item: item[0],
        default=(0.0, None),
    )
    depth, cut = deepest
    if cut is None:
        return 0.0, False
    normal = _axis_normal(cut)
    if normal is None:
        return depth, False
    axis = next(index for index in range(3) if normal[index])
    if depth < stock[axis] - _THROUGH_TOLERANCE_MM:
        return depth, False
    opposite = tuple(-value for value in normal)
    return (depth / 2, True) if opposite in normals else (depth, False)


def _prismatic_requirements(
    step: process_planner.RecognizedFeature,
    stock: tuple[float, float, float],
    normals: frozenset[tuple[float, float, float]] = frozenset(),
) -> OperationRequirements | None:
    if step.feature_id == REVIEW_STEP:
        return None
    _, middle, largest = sorted(stock)
    if step.operation_code == process_planner.OP_DRILLING:
        return OperationRequirements(
            "drilling",
            math.hypot(middle, largest),
            largest,
            tool_diameter_mm=step.diameter_mm,
            reach_mm=step.length_mm,
            stock_size_mm=stock,
        )
    width = _milling_width(step)
    band = _milling_band(width)
    reach, both_sides = _tool_reach(step, stock, normals)
    confined = step.operation_code in {
        process_planner.OP_MILLING,
        "counterbore",
        HOLE_MILLING,
    }
    main_face = _main_face_step(step)
    narrow = band is not None and band[1] is None
    return OperationRequirements(
        "milling",
        math.hypot(middle, largest),
        largest,
        tool_diameter_mm=None if main_face or narrow else (band[1] if band else None),
        reach_mm=reach or None,
        stock_size_mm=stock,
        min_axes=3,
        max_holder_diameter_mm=width if confined and width and reach else None,
        max_corner_radius_mm=width / 2 if confined and width else None,
        min_tool_diameter_mm=FACE_MILL_MIN_DIAMETER_MM if main_face else None,
        max_tool_diameter_mm=width if narrow else None,
        machined_from_both_sides=both_sides,
    )


def _prismatic_zones(
    plan: ProcessPlanResult, triangles: list[Triangle], balance: VolumeBalance
) -> tuple[RouteCostZone, ...]:
    grouped: dict[str, list[tuple[process_planner.RecognizedFeature, float, float]]] = (
        defaultdict(list)
    )
    claimed_faces: set[int] = set()
    unmeasured_steps: list[str] = []
    review_area = 0.0
    review_volume = 0.0
    for step, volume in zip(plan.features, balance.exact_volumes_mm3, strict=True):
        faces = {
            face for start, end in step.face_ranges for face in range(start, end)
        } - claimed_faces
        claimed_faces.update(faces)
        area = math.fsum(
            process_planner._tri_area(triangles[face][1]) for face in faces
        )
        if step.feature_id == REVIEW_STEP or volume is None:
            review_area += area
            review_volume += volume or 0.0
            if step.feature_id and (volume is None or volume >= 0.1 or area > 0.0):
                unmeasured_steps.append(step.feature_id)
            continue
        if _main_face_step(step):
            continue
        code = "DRILL_CNC"
        if step.operation_code != process_planner.OP_DRILLING:
            band = _milling_band(_milling_width(step))
            code = band[0] if band else "MILL_SLOT_REVIEW"
        grouped[code].append((step, volume, area))

    def zone_name(
        rows: list[tuple[process_planner.RecognizedFeature, float, float]],
    ) -> str:
        names = {step.operation_code for step, _, _ in rows}
        specific = {
            PROFILE_MILLING: "Фрезерование наружного контура",
            OPEN_MILLING: "Фрезерование открытых выборок",
            SURFACE_MILLING: "Фрезерование наклонных и криволинейных поверхностей",
            WALL_MILLING: "Фрезерование стенок уступов и выступов",
            FACE_MILLING: "Фрезерование плоскостей и уступов",
            process_planner.OP_DRILLING: "Сверление отверстий",
            HOLE_MILLING: "Фрезерование отверстий",
            process_planner.OP_MILLING: "Фрезерование карманов и пазов",
            "counterbore": "Обработка цековок",
        }
        return (
            specific.get(next(iter(names)), "Фрезерование")
            if len(names) == 1
            else "Фрезерование по зонам"
        )

    zones = tuple(
        RouteCostZone(
            code,
            zone_name(rows),
            math.fsum(volume for _, volume, _ in rows),
            math.fsum(area for _, _, area in rows),
            setups=0,
            pending_reason=(
                "Уточните способ обработки и доступный фрезерный инструмент."
                if code == "MILL_SLOT_REVIEW"
                else None
            ),
            step_ids=tuple(step.feature_id for step, _, _ in rows if step.feature_id),
            drills=tuple(
                RouteDrilling(step.diameter_mm, step.length_mm, step.hole_count)
                for step, _, _ in rows
                if step.operation_code == process_planner.OP_DRILLING
            ),
            shares_setup=True,
            step_amounts=tuple(
                (volume, area) for step, volume, area in rows if step.feature_id
            ),
        )
        for code, rows in grouped.items()
    )
    if unmeasured_steps and (review_volume >= 1.0 or review_area >= MIN_SURFACE_MM2):
        # Остаток с прямым доступом по осям и численный шум снимаются главной
        # операцией вместе со своими поверхностями. На проверку остаётся
        # закрытый материал; остаток в пределах цели (до 0,5% съёма) дают
        # скругления контура и тесселяция сетки.
        attributed = min(review_volume, attributed_residual(balance))
        remaining_volume = max(0.0, review_volume - attributed)
        remaining_area = (
            review_area * remaining_volume / review_volume
            if review_volume
            else review_area
        )
        if not residual_settled(balance) and (
            remaining_volume >= 1.0 or remaining_area >= MIN_SURFACE_MM2
        ):
            zones += (
                RouteCostZone(
                    "PRISMATIC_REVIEW",
                    "Неподтверждённые операции",
                    remaining_volume,
                    remaining_area,
                    0,
                    "Уточните доступ инструмента и съём по оставшимся поверхностям.",
                    step_ids=tuple(unmeasured_steps),
                ),
            )
    return zones


# Суммарная доля щелей тесселяции на общих границах зон, которая не требует
# внимания технолога.
_NOISE_SHARE_PCT = 0.1


def attributed_residual(balance: volume_guard.VolumeBalance) -> float:
    """Остаток, который снимается главной операцией, мм³.

    Материал, к которому инструмент приходит по прямой вдоль оси заготовки,
    удаляется теми же проходами, что и главная плоскость. Отнесённый объём
    не превышает остаток: щели тесселяции могут лежать и вне остатка.
    """
    noise = balance.noise_residual_mm3
    if balance.exact_removed_mm3 > 0 and (
        noise / balance.exact_removed_mm3 * 100 > _NOISE_SHARE_PCT
    ):
        noise = 0.0
    return min(balance.accessible_residual_mm3 + noise, balance.residual_mm3)


def residual_settled(balance: volume_guard.VolumeBalance) -> bool:
    """Остаток после отнесения объяснён и не требует проверки технолога."""
    attributed = attributed_residual(balance)
    assessment = volume_guard.assess_volume_balance(
        balance.exact_removed_mm3,
        balance.accounted_removal_mm3 + attributed,
        max(0.0, balance.residual_mm3 - attributed),
    )
    return assessment.status == "within_target"


@lru_cache(maxsize=6)
def _prismatic_analysis(
    stl: bytes,
    mesh: MeshMeasurements,
    stock: prismatic_route.StockBox,
    hints: tuple[prismatic_route.Axis, ...],
) -> PrismaticAnalysis | None:
    try:
        triangles = process_planner.parse_stl_triangles(stl)
        if not triangles:
            return None
        plan = prismatic_route.build_route(triangles, mesh.volume_mm3, stock, hints)
        balance = (
            volume_guard.compute_volume_balance(triangles, plan)
            if plan.mesh_face_count is not None
            else None
        )
        zones = (
            _prismatic_zones(plan, triangles, balance) if balance is not None else ()
        )
        if balance is None:
            plan = replace(
                plan,
                diagnostics=(
                    *plan.diagnostics,
                    "Объём отдельных зон не подтверждён. Начисления предварительные.",
                ),
            )
        face_step_ids = (
            tuple(
                step.feature_id
                for step, volume in zip(
                    plan.features, balance.exact_volumes_mm3, strict=True
                )
                if _main_face_step(step)
                and step.feature_id is not None
                and volume is not None
            )
            if balance is not None
            else ()
        )
        return PrismaticAnalysis(plan, balance, zones, face_step_ids)
    except Exception:  # noqa: BLE001 — геометрия может оставаться доступной как превью
        logger.exception("Could not analyze prismatic STL")
        return None


def analyze_prismatic(
    stl: bytes,
    mesh: MeshMeasurements,
    stock: prismatic_route.StockBox,
    hints: tuple[prismatic_route.Axis, ...] = (),
) -> PrismaticAnalysis | None:
    # Preview, calculation and batch ladder can ask for the same mesh at once.
    with _prismatic_lock:
        return _prismatic_analysis(stl, mesh, stock, hints)


def _hole_review_faces(
    step: process_planner.RecognizedFeature,
    volume: float | None,
    source: RecognitionSource | None,
) -> tuple[int, ...] | None:
    if (
        source is None
        or volume is None
        or volume <= 0
        or not (
            step.method_basis is not None
            or step.method_review
            and step.operation_code == process_planner.OP_DRILLING
        )
    ):
        return None
    return source.faces_in_ranges(step.face_ranges) or None


def apply_step_hole_choices(
    analysis: PrismaticAnalysis | None,
    stl: bytes,
    source: RecognitionSource,
    choices: tuple[StepHoleChoice, ...],
) -> PrismaticAnalysis:
    if analysis is None or analysis.balance is None:
        raise ValueError(
            "Для подтверждения отверстий нужен рассчитанный съём по зонам."
        )
    features = list(analysis.plan.features)
    candidates: dict[tuple[int, ...], list[int]] = defaultdict(list)
    for index, (feature, volume) in enumerate(
        zip(features, analysis.balance.exact_volumes_mm3, strict=True)
    ):
        faces = _hole_review_faces(feature, volume, source)
        if faces is not None:
            candidates[faces].append(index)
    for choice in choices:
        matches = candidates.get(choice.face_ids, [])
        if len(matches) != 1:
            faces_label = ", ".join(str(face) for face in choice.face_ids)
            raise ValueError(
                f"Группа граней {faces_label} не совпадает с одним переходом "
                "текущего маршрута. Сбросьте выбор и проверьте переход."
            )
        index = matches[0]
        step = features[index]
        method = "Фрезерование" if choice.operation == HOLE_MILLING else "Сверление"
        features[index] = replace(
            step,
            operation_code=choice.operation,
            title=f"{method} · {step.title}",
            method_review=False,
            method_basis=choice.basis,
        )
    plan = replace(analysis.plan, features=tuple(features))
    triangles = process_planner.parse_stl_triangles(stl)
    return replace(
        analysis, plan=plan, zones=_prismatic_zones(plan, triangles, analysis.balance)
    )


def _route_zones(
    plan: ProcessPlanResult,
    triangles: list[Triangle],
    balance: VolumeBalance | None,
) -> tuple[RouteCostZone, ...]:
    grouped: dict[str, list[tuple[int, float, float, str | None]]] = defaultdict(list)
    drills: dict[str, list[RouteDrilling]] = defaultdict(list)
    saw_area = 0.0
    claimed_faces: set[int] = set()
    for index, step in enumerate(plan.features):
        if step.requirements is None or step.requirements.process not in _PROCESS_COSTS:
            continue
        process = step.requirements.process
        if process == "drilling":
            if step.feature_id == "bore-pilot":
                process = "pilot_drilling"
            drills[process].append(
                RouteDrilling(step.diameter_mm, step.length_mm, step.hole_count)
            )
        if process == "sawing":
            saw_area += math.pi * (step.requirements.part_diameter_mm / 2) ** 2
        faces = {
            face for start, end in step.face_ranges for face in range(start, end)
        } - claimed_faces
        claimed_faces.update(faces)
        area = math.fsum(
            process_planner._tri_area(triangles[face][1]) for face in faces
        )
        volume = balance.exact_volumes_mm3[index] if balance is not None else None
        grouped[process].append(
            (step.setup_number, volume or 0.0, area, step.feature_id)
        )
    return tuple(
        RouteCostZone(
            code=code,
            name=name,
            volume_mm3=math.fsum(volume for _, volume, _, _ in steps),
            area_mm2=math.fsum(area for _, _, area, _ in steps),
            setups=len({setup for setup, _, _, _ in steps}),
            pending_reason=(
                "Требуется сверка объёма операции по сетке."
                if balance is None
                else None
            ),
            step_ids=tuple(
                step_id for _, _, _, step_id in steps if step_id is not None
            ),
            drills=tuple(drills[process]),
            shares_setup=process == "pilot_drilling",
            saw_area_mm2=saw_area if process == "sawing" else None,
            step_amounts=tuple(
                (volume, area) for _, volume, area, step_id in steps if step_id
            ),
        )
        for process, steps in grouped.items()
        for code, name in (_PROCESS_COSTS[process],)
    )


@lru_cache(maxsize=4)
def _gear_analysis(
    stl: bytes, mesh: MeshMeasurements, stock: RoundStock | None
) -> GearAnalysis | None:
    if mesh.inclined_rotational_axis:
        return None
    triangles, axis = route_geometry.aligned_triangles(
        stl, mesh.extents_mm, mesh.rotation_axis
    )
    detailed = route_geometry.recognize_axial_geometry(triangles)
    if detailed is None or detailed.gear is None:
        return None
    if stock is None:
        return GearAnalysis(detailed, axis, None, (), 1)
    plan = axial_route.build_axial_route(
        detailed, mesh.volume_mm3, scad_code=None, declarations=None, round_stock=stock
    )
    balance = volume_guard.compute_volume_balance(triangles, plan)
    turning_setups = len(
        {
            step.setup_number
            for step in plan.features
            if step.requirements is not None and step.requirements.process == "turning"
        }
    )
    return GearAnalysis(
        detailed, axis, balance, _route_zones(plan, triangles, balance), turning_setups
    )


def analyze_gear(
    stl: bytes, mesh: MeshMeasurements, stock: RoundStock | None
) -> GearAnalysis | None:
    # Расчёт партии и лестница тиражей запрашиваются параллельно
    # и используют одну и ту же проверку объёмов.
    with _gear_lock:
        return _gear_analysis(stl, mesh, stock)


class RecognizedFeatureDTO(BaseModel):
    """КТЭ технологического маршрута (зона Z для подсветки во вьюпорте)."""

    step_order: int
    setup_number: int
    operation_code: str
    title: str
    z_start_mm: float
    z_end_mm: float
    diameter_mm: float
    length_mm: float
    volume_mm3: float
    inner_diameter_mm: float = 0.0
    hole_count: int = 1
    source_type: str = "stl_auto"
    exact_volume_mm3: float | None = None
    d_from_mm: float | None = None
    d_to_mm: float | None = None
    feature_id: str | None = None
    setup_title: str | None = None
    depends_on: tuple[str, ...] = ()
    face_ranges: tuple[tuple[int, int], ...] = ()
    cut_zones: tuple[RadialCut | SlotCut | ProfileCut, ...] = ()
    show_cut_zone: bool = False
    requirements: OperationRequirements | None = None
    # Прогоны смежных интервалов покрытия (пунктир зоны без пересечения
    # непокрытых участков — конверт «резал» червяк, КП «Червяк»)
    zone_segments: tuple[tuple[float, float], ...] = ()
    resources: ResourceAssessment | None = None
    assigned_resource: ResourceCandidate | None = None
    resource_source: Literal["automatic"] | None = None
    finish_area_mm2: float | None = None
    method_review: bool = False
    method_basis: str | None = None
    hole_review_face_ids: tuple[int, ...] | None = None
    azimuth_deg: float | None = None
    through: bool = False
    opens_into_passage: bool = False
    recess_kind: Literal["pocket", "slot"] | None = None
    thread_designation: str | None = None
    thread_pitch_mm: float | None = None


class ChipVolumeBalanceDTO(BaseModel):
    """Сверка закона сохранения стружки (Volumetric Delta Guard)."""

    exact_removed_mm3: float
    features_sum_mm3: float
    residual_mm3: float
    deviation_percent: float
    residual_z_range_mm: tuple[float, float] | None = None
    accounted_removal_mm3: float | None = None
    # Часть остатка с прямым доступом по осям, снятая главной операцией.
    accessible_residual_mm3: float | None = None


class SuggestedRouteDTO(BaseModel):
    """Авто-определённые этапы обработки (SequenceEngine, чистый UI-слой)."""

    part_family: str
    needs_reposition: bool
    recommended_aux_codes: list[str]
    features: list[RecognizedFeatureDTO]
    stock_diameter_mm: float | None = None
    stock_length_mm: float | None = None
    stock_box_mm: list[float] | None = None
    blank_volume_mm3: float = 0.0
    net_volume_mm3: float = 0.0
    removed_volume_mm3: float = 0.0
    chamfer_count: int = 0
    groove_count: int = 0
    chip_volume_balance: ChipVolumeBalanceDTO | None = None
    equipment_warnings: list[str] | None = None
    stock_center_xy: tuple[float, float] = (0.0, 0.0)
    stock_z_start_mm: float | None = None
    mesh_face_count: int | None = None
    mesh_face_limit: int | None = None
    # Канонизация лежачей детали: ось вала (X/Y) была повёрнута на Z для
    # анализа; зоны, центр заготовки и Z-интервалы — в повёрнутой системе
    axis_rotation: Literal["x", "y"] | None = None
    gear: GearParameters | None = None
    bore_tolerance: str | None = None
    keyway_tolerance: str | None = None
    diagnostics: tuple[str, ...] = ()
    mesh_sha256: str | None = None
    cut_ref: str | None = None


def route_to_dto(
    plan: ProcessPlanResult,
    balance: VolumeBalance | None = None,
    axis_rotation: Literal["x", "y"] | None = None,
    *,
    stl: bytes | None = None,
    step_source: RecognitionSource | None = None,
) -> SuggestedRouteDTO:
    exact = balance.exact_volumes_mm3 if balance is not None else ()
    # Тома переходов без размазки («честность маршрута»): зоновые и
    # замыкающий фрезерный — точные булевы, чистовой припуск — модельный
    # (поверхностная оценка); остаток НЕ распределяется пропорционально
    calibrated = (
        volume_guard.calibrate_feature_volumes(
            [f.volume_mm3 for f in plan.features],
            balance.exact_volumes_mm3,
            balance.residual_mm3,
        )
        if balance is not None
        else None
    )
    areas = route_geometry.unique_surface_areas(
        (
            process_planner.parse_stl_triangles(stl)
            if stl is not None and plan.mesh_face_count
            else []
        ),
        plan.features,
    )
    # Если остаток после отнесения объяснён, шаг остатка не требует проверки
    # технолога. Для STEP порядок подтверждения не меняется: там отнесения нет.
    residual_attributed = bool(
        balance is not None
        and balance.residual_mm3 > 0
        and attributed_residual(balance) > 0
        and residual_settled(balance)
    )
    normals = access_normals(plan)
    return SuggestedRouteDTO(
        part_family=plan.part_family,
        needs_reposition=plan.needs_reposition,
        recommended_aux_codes=list(plan.recommended_aux_codes),
        features=[
            RecognizedFeatureDTO(
                step_order=f.step_order,
                setup_number=f.setup_number,
                operation_code=f.operation_code,
                title=(
                    "Оставшиеся поверхности и съём · отнесён к главной операции"
                    if residual_attributed and f.feature_id == REVIEW_STEP
                    else f.title
                ),
                z_start_mm=f.z_start_mm,
                z_end_mm=f.z_end_mm,
                diameter_mm=f.diameter_mm,
                length_mm=f.length_mm,
                volume_mm3=(
                    calibrated[i] if calibrated is not None else round(f.volume_mm3, 1)
                ),
                inner_diameter_mm=f.inner_diameter_mm or 0.0,
                hole_count=f.hole_count,
                source_type=f.source_type,
                exact_volume_mm3=exact[i] if i < len(exact) else None,
                d_from_mm=f.d_from_mm,
                d_to_mm=f.d_to_mm,
                feature_id=f.feature_id,
                setup_title=f.setup_title,
                depends_on=f.depends_on,
                face_ranges=f.face_ranges,
                cut_zones=(
                    ()
                    if f.outside_profile or f.operation_code == FACE_MILLING
                    else f.cut_zones
                ),
                show_cut_zone=f.show_cut_zone,
                requirements=f.requirements
                or (
                    _prismatic_requirements(f, plan.stock_box_mm, normals)
                    if plan.stock_box_mm is not None
                    and plan.mesh_face_count is not None
                    else None
                ),
                finish_area_mm2=areas[i],
                zone_segments=f.zone_segments,
                method_review=(
                    False
                    if residual_attributed and f.feature_id == REVIEW_STEP
                    else f.method_review
                ),
                method_basis=(
                    "Съём доступен по оси заготовки и относится к главной операции"
                    if residual_attributed and f.feature_id == REVIEW_STEP
                    else f.method_basis
                ),
                hole_review_face_ids=_hole_review_faces(
                    f, exact[i] if i < len(exact) else None, step_source
                ),
                azimuth_deg=f.azimuth_deg,
                through=f.through,
                opens_into_passage=f.opens_into_passage,
                recess_kind=f.recess_kind,
                thread_designation=f.thread_designation,
                thread_pitch_mm=f.thread_pitch_mm,
            )
            for i, f in enumerate(plan.features)
            if f.feature_id != REVIEW_STEP
            or balance is None
            or bool(f.face_ranges)
            or (i < len(exact) and bool(exact[i]))
        ],
        stock_diameter_mm=plan.stock_diameter_mm,
        stock_length_mm=plan.stock_length_mm,
        stock_box_mm=(
            list(plan.stock_box_mm) if plan.stock_box_mm is not None else None
        ),
        blank_volume_mm3=round(plan.blank_volume_mm3, 1),
        net_volume_mm3=round(plan.net_volume_mm3, 1),
        removed_volume_mm3=round(plan.removed_volume_mm3, 1),
        chamfer_count=plan.chamfer_count,
        groove_count=plan.groove_count,
        stock_center_xy=plan.stock_center_xy,
        stock_z_start_mm=plan.stock_z_start_mm,
        mesh_face_count=plan.mesh_face_count,
        mesh_face_limit=plan.mesh_face_limit,
        axis_rotation=axis_rotation,
        mesh_sha256=hashlib.sha256(stl).hexdigest() if stl is not None else None,
        cut_ref=(
            register_cut_source(
                stl, plan, axis_rotation, balance, step_source=step_source
            )
            if stl is not None
            else None
        ),
        gear=plan.gear,
        bore_tolerance=plan.bore_tolerance,
        keyway_tolerance=plan.keyway_tolerance,
        diagnostics=plan.diagnostics,
        chip_volume_balance=(
            ChipVolumeBalanceDTO(
                exact_removed_mm3=balance.exact_removed_mm3,
                features_sum_mm3=balance.features_sum_mm3,
                residual_mm3=balance.residual_mm3,
                deviation_percent=balance.deviation_percent,
                residual_z_range_mm=balance.residual_z_range_mm,
                accounted_removal_mm3=balance.accounted_removal_mm3,
                accessible_residual_mm3=round(attributed_residual(balance), 1),
            )
            if balance is not None
            else None
        ),
    )


def suggest_route(
    stl_bytes: bytes,
    mesh: MeshMeasurements,
    scad_code: str | None = None,
    declarations: RouteDeclarations | None = None,
    *,
    prismatic_hints: tuple[prismatic_route.Axis, ...] = (),
    step_source: RecognitionSource | None = None,
    round_stock: RoundStock | None = None,
    threads: tuple[CadThread, ...] = (),
    default_pressure_angle_deg: float = axial_route.DEFAULT_GEAR_PRESSURE_ANGLE_DEG,
) -> SuggestedRouteDTO | None:
    """Маршрут не должен ронять превью: любая ошибка анализа -> None."""
    axis_rotation: Literal["x", "y"] | None = None
    try:
        triangles, axis_rotation = route_geometry.aligned_triangles(
            stl_bytes, mesh.extents_mm, mesh.rotation_axis
        )
        if not triangles:
            return _unresolved_thread_route(threads)
        if (
            threads
            and mesh.is_watertight
            and not mesh.inclined_rotational_axis
            and (
                round_stock is not None
                or detect_morphology(mesh.principal_inertia, mesh.radial_section_cv)
                == MORPHOLOGY_TURNING
            )
        ):
            threaded_plan = threaded_turning.plan(
                triangles, mesh.volume_mm3, axis_rotation, threads, round_stock
            )
            if threaded_plan is not None:
                return route_to_dto(
                    threaded_plan, axis_rotation=axis_rotation, stl=stl_bytes
                )
        detailed = (
            route_geometry.recognize_axial_geometry(triangles)
            if mesh.is_watertight
            else None
        )
        if detailed is not None:
            plan = axial_route.build_axial_route(
                detailed,
                mesh.volume_mm3,
                scad_code=scad_code,
                declarations=declarations,
                round_stock=round_stock,
                default_pressure_angle_deg=default_pressure_angle_deg,
            )
        else:
            morphology = detect_morphology(
                mesh.principal_inertia, mesh.radial_section_cv
            )
            if morphology == MORPHOLOGY_MILLING and mesh.is_watertight:
                analysis = analyze_prismatic(
                    stl_bytes,
                    mesh,
                    stock_box_dimensions(mesh.extents_mm, DEFAULT_MODEL_ALLOWANCE_MM),
                    prismatic_hints,
                )
                if analysis is not None:
                    return append_unresolved_threads(
                        route_to_dto(
                            analysis.plan,
                            analysis.balance,
                            stl=stl_bytes,
                            step_source=step_source,
                        ),
                        threads,
                    )
            plan = process_planner.analyze_triangles_and_build_route(
                triangles,
                v_net_mm3=mesh.volume_mm3,
                axial_cv=mesh.radial_section_cv,
                morphology=morphology,
                round_stock=round_stock,
            )
        if mesh.is_watertight and len(triangles) <= 300_000:
            try:
                plan = route_geometry.add_preview_openings(triangles, plan)
            except (ValueError, RuntimeError):
                logger.debug("Could not refine preview openings", exc_info=True)
        if plan.part_family == process_planner.PART_FAMILY_ROD:
            # У старой укрупнённой строки Ø означал диаметр фрезы.
            features = tuple(
                (
                    step
                    if step.operation_code != process_planner.OP_MILLING
                    or step.face_ranges
                    else replace(
                        step,
                        title="Внеосевые поверхности требуют проверки",
                        diameter_mm=0,
                        method_review=True,
                    )
                )
                for step in plan.features
            )
            plan = replace(plan, features=features)
    except Exception:  # noqa: BLE001 — маршрут вторичен относительно превью
        logger.exception("Could not analyze STL for process planning")
        return _unresolved_thread_route(threads)
    balance = volume_guard.compute_volume_balance(triangles, plan)
    result = route_to_dto(plan, balance, axis_rotation, stl=stl_bytes)
    if plan.mesh_face_count is None:
        result.diagnostics += (
            "Распознавание по габаритам. Зоны и применимость требуют проверки.",
        )
    if declarations and declarations.gear and not result.gear:
        result.diagnostics += (
            "Венец не подтверждён сечениями сетки. Проверьте модель и её ось.",
        )
    return append_unresolved_threads(result, threads)


def _unresolved_thread_route(
    threads: tuple[CadThread, ...],
) -> SuggestedRouteDTO | None:
    if not threads:
        return None
    return append_unresolved_threads(
        SuggestedRouteDTO(
            part_family="unknown",
            needs_reposition=False,
            recommended_aux_codes=[],
            features=[],
        ),
        threads,
    )


def append_unresolved_threads(
    route: SuggestedRouteDTO, threads: tuple[CadThread, ...]
) -> SuggestedRouteDTO:
    if threads:
        order = max((step.step_order for step in route.features), default=0)
        setup = max((step.setup_number for step in route.features), default=0) + 1
        pending = threaded_turning.unresolved_threads(threads, order=order, setup=setup)
        route.features.extend(
            route_to_dto(
                ProcessPlanResult(
                    part_family=route.part_family,
                    needs_reposition=False,
                    recommended_aux_codes=(),
                    features=pending,
                )
            ).features
        )
    return route


def turning_zones(
    route: SuggestedRouteDTO, material_iso_group: str
) -> tuple[RouteCostZone, ...]:
    """Keep unsupported steps pending and estimate the validated pilot scope."""
    split_turning = any(step.operation_code == "centering" for step in route.features)
    codes = {
        "sawing": ("SAW_CUT", "Отрезка прутка"),
        "centering": ("CENTER_DRILL", "Центрование"),
        "drilling": ("DRILL_CNC", "Сквозное сверление"),
        "drilling_enlarge": ("DRILL_ENLARGE", "Рассверливание"),
        "boring_rough": ("TURN_CNC_INT_ROUGH", "Черновая расточка"),
        "boring_finish": ("TURN_CNC_INT_FINISH", "Чистовая расточка"),
        "grooving": ("TURN_GROOVE", "Точение канавки"),
    }
    zones = []
    for step in route.features:
        if step.feature_id is None:
            continue
        op = step.operation_code
        if (
            op == "thread_external"
            and material_iso_group == "P"
            and step.thread_pitch_mm == threaded_turning.EXTERNAL_PILOT_PITCH_MM
            and step.length_mm > 0
            and step.volume_mm3 > 0
            and step.finish_area_mm2
        ):
            passes = threaded_turning.EXTERNAL_PILOT_PASSES
            rpm = threaded_turning.EXTERNAL_PILOT_RPM
            pitch = step.thread_pitch_mm
            minutes = step.length_mm * passes / (pitch * rpm)
            zones.append(
                RouteCostZone(
                    code="THREAD_EXTERNAL",
                    name="Нарезание наружной резьбы",
                    volume_mm3=step.volume_mm3,
                    area_mm2=step.finish_area_mm2,
                    setups=0,
                    step_ids=(step.feature_id,),
                    shares_setup=True,
                    norm_time_min=minutes,
                    norm_basis=(
                        f"Резьбовой ход {step.length_mm:g} мм, "
                        f"{passes} прохода, {rpm} об/мин, шаг {pitch:g} мм"
                    ),
                    norm_time_source=TimeSourceDTO(
                        kind="rule_estimate",
                        reference="Длина по модели · контрольный режим ADEM 010",
                    ),
                )
            )
            continue
        if op in threaded_turning.THREAD_OPERATIONS:
            code, title = op.upper(), step.title
            reason = (
                "Требуется определить длину наружной резьбы по модели."
                if op == "thread_external" and step.length_mm <= 0
                else threaded_turning.THREAD_NORM_REQUIRED
            )
        elif split_turning and op in codes:
            code, title = codes[op]
            reason = "Требуется подтвердить норму и объём перехода."
        else:
            continue
        zones.append(
            RouteCostZone(code, title, 0, 0, 0, reason, step_ids=(step.feature_id,))
        )
    return tuple(zones)


async def gear_pressure_angle_default(uow: UnitOfWork) -> float:
    """Угол профиля венца по умолчанию для маршрута превью.

    Коэффициент НСИ GEAR_PRESSURE_ANGLE (строки нет — 20° исходного контура
    по ГОСТ). Ошибка чтения НСИ не роняет превью: принимается 20°.
    """
    try:
        value = await nsi_cached_async(
            ("coef", "GEAR_PRESSURE_ANGLE", "DEFAULT"),
            partial(
                uow.coefficients.get_multiplier,
                CoefficientType.GEAR_PRESSURE_ANGLE,
                "DEFAULT",
            ),
        )
    except Exception:  # noqa: BLE001 — параметр вторичен относительно превью
        logger.exception("Could not load gear pressure angle default")
        return axial_route.DEFAULT_GEAR_PRESSURE_ANGLE_DEG
    return value if value is not None else axial_route.DEFAULT_GEAR_PRESSURE_ANGLE_DEG


async def attach_equipment_warnings(
    route: SuggestedRouteDTO | None, uow: UnitOfWork
) -> SuggestedRouteDTO | None:
    """Габаритные лимиты оборудования («честность», Этап 3): информационно,
    ошибки НСИ не должны ронять маршрут."""
    if route is None:
        return None
    service = MasterDataService(uow)
    steps = [feature for feature in route.features if feature.requirements is not None]
    if steps:
        try:
            capabilities = await service.route_capabilities()
        except Exception:  # noqa: BLE001
            logger.exception("Could not load work center capabilities")
            route.diagnostics += (
                "Паспорта оборудования недоступны. Применимость не проверена.",
            )
        else:
            assign_equipment(route, capabilities)
        return route
    with contextlib.suppress(Exception):  # noqa: BLE001 — предупреждения вторичны
        route.equipment_warnings = await service.equipment_warnings_for_plan(
            part_family=route.part_family,
            stock_diameter_mm=route.stock_diameter_mm,
            stock_length_mm=route.stock_length_mm,
        )
    return route


def assign_equipment(
    route: SuggestedRouteDTO,
    capabilities: list[CenterCapability],
    material_iso_group: str | None = None,
) -> None:
    groups: dict[int, list[RecognizedFeatureDTO]] = defaultdict(list)
    for feature in route.features:
        if feature.requirements is None:
            continue
        feature.resources = assess_operation(
            feature.requirements, capabilities, material_iso_group
        )
        feature.assigned_resource = None
        feature.resource_source = None
        groups[feature.setup_number].append(feature)
    for group in groups.values():
        assessments = [step.resources for step in group if step.resources is not None]
        check_shared_setup(assessments)
        if not assessments or any(
            assessment.status != "compatible" for assessment in assessments
        ):
            continue
        choice = min(
            assessments[0].candidates,
            key=lambda item: (
                item.machine_rate_per_min is None or item.machine_rate_per_min <= 0,
                item.machine_rate_per_min or 0,
                item.center_code,
                item.workholding,
            ),
        )
        for step, assessment in zip(group, assessments, strict=True):
            step.assigned_resource = next(
                candidate
                for candidate in assessment.candidates
                if (candidate.center_code, candidate.workholding)
                == (choice.center_code, choice.workholding)
            )
            step.resource_source = "automatic"
