"""Определение этапов обработки (КТЭ) и технологической очерёдности по STL.

Двухуровневый анализатор (ТЗ «Разработка системы определения этапов.md»):

1. Нормально-осевая кластеризация треугольников — технические корзины по
   углу нормали к оси Z и коллинеарности радиус-вектору: торцы, наружные
   цилиндрические ступени, осевые отверстия/расточки, конусы/фаски,
   внеосевые элементы (пазы/лыски). Послойное сечение — срез на ЦЕНТРЕ
   каждого бина: в слой попадает точный радиус стенки на высоте среза
   (вершины лежат на поверхности), без смещения центроида веерной грани
   и дублей стенки в граничных слоях на стыках ступеней. Контурное
   разделение слоёв по радиальным кластерам («Итоги по расчету
   операций», §4): наружный контур слоя — максимальный кластер,
   центральное отверстие — минимальный, расширения — кольца от
   материальной границы.
2. SequenceEngine — матрица приоритетов stage_order/setup_number:
    10 заготовка -> 20..39 токарный уст. А -> 40..59 уст. Б (reposition;
    глухие внутренние элементы, недостижимые со стороны А по прямой
    видимости инструмента) -> 60..79 фрезерно-сверлильная
    группа -> 80..99 финиш (deburring).

Классификатор семейства детали (rod/plate) связан с существующей
морфологией feature_pipeline.detect_morphology (radial_section_cv);
гексагон и квадрат остаются фрезерными, как принято в проекте.

Маршрут информационный (UI-таймлайн и координатная подсветка зон):
расчёт стоимости (costing) и контракты расчёта не затрагиваются.

Чистый домен: вход — последовательность треугольников (нормаль + 3
вершины), никаких trimesh/numpy/БД; бинарный и ASCII STL парсятся
собственным struct-парсером (binstl превью — всегда бинарный).

Конвенция осей: ось вращения/высота — Z (как в OpenSCAD); фронт
рендерит пояс подсветки в тех же осях, что и ScadModel (rotateX).
"""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from app.domain.engine.feature_pipeline import (
    MORPHOLOGY_MILLING,
    MORPHOLOGY_TURNING,
    ROTATIONAL_SECTION_CV,
)
from app.domain.engine.geometry import (
    RoundStock,
    rotation_axis_by_extents,
    rotation_blank_mm3,
)

PART_FAMILY_ROD = "rod"
PART_FAMILY_PLATE = "plate"

OP_SAWING = "sawing"
OP_FACING = "facing"
OP_TURNING_ROUGH = "turning_rough"
OP_TURNING_FINISH = "turning_finish"
OP_DRILLING = "drilling"
OP_BORING = "boring"
OP_FACE_GROOVING = "face_grooving"
OP_GROOVING = "grooving"
OP_MILLING = "milling"

# Пороги классификации нормалей (мягкие — устойчивы к $fn=64-сеткам)
_FLAT_NZ = 0.92  # |nz| выше — торцы/плоские (Face/Shoulder)
_SIDE_NZ = 0.35  # |nz| ниже — цилиндрические/призматические стенки
_RADIAL_DOT = 0.85  # коллинеарность нормали радиус-вектору (наружу/внутрь)
_OUTER_DOT = 0.85  # то же для конусов (фаски/коническое точение)

# Пороги технические (мм)
_MIN_STEP_LEN_MM = 1.5  # короче — артефакт тесселяции, не ступень
_GROOVE_MAX_LEN_MM = 6.0  # узкая ступень, зажатая большими Ø — канавка
_CHAMFER_MAX_LEN_MM = 3.0  # конус короче — фаска, длиннее — коническое точение
_BORE_DRILL_MAX_D_MM = 30.0  # Ø<=30 — сверление, больше — растачивание
_MIN_CHIP_VOLUME_MM3 = 50.0  # черновой проход выделяется от этого съёма
_FINISH_MERGE_D_MM = 0.3  # слипание смежных интервалов чистового (шум фасок)
_MIN_MILL_AREA_MM2 = 25.0  # внеосовые грани: меньше — шум тесселяции
_TOP_FACING_MM = 1.0  # съём торцевания верхней плоскости (плита)
_BOTTOM_FINISH_MM = 0.8  # съём нижней плоскости/фаски (плита)
_PLATE_ALLOWANCE_XY_MM = 4.0  # припуск плиты по X/Y (по 2 мм на сторону)
_PLATE_ALLOWANCE_Z_MM = 2.0  # припуск плиты по высоте
_BOTTOM_CHAMFER_ZONE_MM = 3.0  # зона нижних фасок (недоступны сверху)
_PLATE_HOLE_EQ_D_MM = 16.0  # эквивалент Ø сквозных отверстий плиты (V=A·d/4)

# Контурное разделение вместо медианы («Итоги по расчету операций», §4):
_CLUSTER_GAP_MM = 1.2  # цепочка радиусов в один кластер внутри Z-слоя
_ENL_MIN_STEP_MM = 2.0  # приращение внутреннего кластера: меньше — дубль тесселяции
_CONSOLIDATE_D_MM = 2.5  # склейка близких Ø в один переход (анти-«зебра»)
_THROUGH_EDGE_TOL_MM = 2.5  # допуск покрытия длины детали для сквозного отверстия
_PRE_DRILL_MM = 5.0  # запас сверла под растачивание: Øрасточки − 5 (12..30)
_LOS_RADIUS_TOL_MM = 1.0  # допуск радиуса при проверке видимости инструмента
_LOS_Z_TOL_MM = 1.5  # допуск границы Z при проверке (полбины + стык)
_AXIAL_SECTORS = 72
_MIN_AXIAL_SECTORS = 48

# «Честность маршрута» (аудит «Вывод расчета в проекте», Часть I):
_END_GAP_MAX_MM = 6.0  # незакрытый конец детали (конусные фаски) — продлить зону
_FINISH_ALLOWANCE_MM = 0.5  # чистовой припуск по поверхности (модель объёма)
_THROUGH_DRILL_MAX_D_MM = 50.0  # корпусное сверло под сквозную расточку (d − 3)
_FACE_GROOVE_MIN_D_MM = 60.0  # кольцо меньше — обычная расточка/цековка
_FACE_GROOVE_MIN_DEPTH_MM = 8.0  # мельче — растачиваем без трепанации
_FACE_GROOVE_WINDOW_MM = 10.0  # окно поиска перемычки над/под выточкой
_MILL_SPLIT_VOLUME_MM3 = 50_000.0  # фрезерный съём выше — черн/чист пара
_MILL_ROUGH_TOOL_D_MM = 20.0  # черновая фреза выборки окон
_MILL_FINISH_TOOL_D_MM = 10.0  # чистовая фреза обхода контуров

# Приоритет переходов внутри одного установа (SequenceEngine):
# подрезка торца -> черновое точение (по убыванию Ø) -> сверление ->
# растачивание (по возрастанию Ø) -> чистовой проход -> канавки
# (режутся от ГОТОВОЙ шейки: размер канавки привязан к чистовому Ø) ->
# фрезерование
_OP_PRIORITY: dict[str, int] = {
    OP_SAWING: -1,
    OP_FACING: 0,
    OP_TURNING_ROUGH: 1,
    OP_DRILLING: 2,
    OP_BORING: 3,
    OP_FACE_GROOVING: 3,
    OP_TURNING_FINISH: 4,
    OP_GROOVING: 5,
    OP_MILLING: 6,
}

Triangle = tuple[tuple[float, float, float], Sequence[tuple[float, float, float]]]


@dataclass(frozen=True)
class RadialCut:
    x_mm: float
    y_mm: float
    z_min_mm: float
    z_max_mm: float
    r_inner_mm: float
    r_outer_mm: float


@dataclass(frozen=True)
class SlotCut:
    x_mm: float
    y_mm: float
    z_min_mm: float
    z_max_mm: float
    width_mm: float
    radius_mm: float
    angle_rad: float


@dataclass(frozen=True)
class CutFrame:
    origin: tuple[float, float, float]
    u: tuple[float, float, float]
    v: tuple[float, float, float]
    normal: tuple[float, float, float]


@dataclass(frozen=True)
class ProfileCut:
    x_mm: float
    y_mm: float
    z_min_mm: float
    z_max_mm: float
    width_mm: float
    length_mm: float
    angle_rad: float
    profile_xy: tuple[tuple[float, float], ...]
    frame: CutFrame | None = None
    holes_xy: tuple[tuple[tuple[float, float], ...], ...] = ()


@dataclass(frozen=True)
class OperationRequirements:
    process: str
    part_diameter_mm: float
    part_length_mm: float
    tool_diameter_mm: float | None = None
    reach_mm: float | None = None
    first_cut_diameter_mm: float | None = None
    slot_width_mm: float | None = None
    gear_module_mm: float | None = None
    gear_helix_deg: float | None = None
    gear_pressure_angle_deg: float | None = None
    stock_size_mm: tuple[float, float, float] | None = None
    min_axes: int | None = None
    max_holder_diameter_mm: float | None = None
    max_corner_radius_mm: float | None = None
    # Открытое торцевание: производительностью Q этой операции обладает только
    # крупная фреза, поэтому концевые фрезы меньшего диаметра не подходят.
    min_tool_diameter_mm: float | None = None
    # Зона уже 3 мм: подойдёт любая фреза не шире зоны, номинал не задан.
    max_tool_diameter_mm: float | None = None
    # Сквозная зона при установе с обратной стороны: каждая половина глубины
    # снимается со своей стороны, поэтому вылет инструмента вдвое меньше.
    machined_from_both_sides: bool = False


def round_stock_requirements(
    stock: RoundStock,
) -> tuple[OperationRequirements, OperationRequirements]:
    return (
        OperationRequirements("sawing", stock.diameter_mm, stock.purchase_length_mm),
        OperationRequirements("turning", stock.diameter_mm, stock.after_saw_length_mm),
    )


@dataclass(frozen=True)
class GearParameters:
    teeth: int
    width_mm: float
    helix_deg: float
    module_mm: float | None = None
    pressure_angle_deg: float | None = None
    source: Literal["mesh", "scad", "manual"] = "mesh"


@dataclass(frozen=True)
class RecognizedFeature:
    """Распознанный КТЭ в маршруте (шаг технологической последовательности).

    z_start_mm/z_end_mm — зона обработки вдоль оси Z для подсветки во
    вьюпорте (может выходить за габарит детали: съём ведётся от заготовки).
    """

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
    source_type: Literal["stl_auto", "scad_auto"] = "stl_auto"
    # Трассируемость («честность», Этап 4): диапазон Ø перехода
    # (d_from → d_to); None — не определён (чистовая/фрезерная консолид.)
    d_from_mm: float | None = None
    d_to_mm: float | None = None
    feature_id: str | None = None
    setup_title: str | None = None
    depends_on: tuple[str, ...] = ()
    face_ranges: tuple[tuple[int, int], ...] = ()
    cut_zones: tuple[RadialCut | SlotCut | ProfileCut, ...] = ()
    show_cut_zone: bool = False
    requirements: OperationRequirements | None = None
    # Сегменты зоны для пунктира вьюпорта (прогоны смежных интервалов
    # покрытия): конверт z_start..z_end может включать НЕпокрытые участки
    # (коннекторы «резали» червяк у прохода на буртик — КП «Червяк»)
    zone_segments: tuple[tuple[float, float], ...] = ()
    method_review: bool = False
    method_basis: str | None = None
    azimuth_deg: float | None = None
    through: bool = False
    opens_into_passage: bool = False
    tool_clearance_mm: float | None = None
    milling_direction: tuple[float, float, float] | None = None
    outside_profile: bool = False
    recess_kind: Literal["pocket", "slot"] | None = None
    thread_designation: str | None = None
    thread_pitch_mm: float | None = None


@dataclass(frozen=True)
class ProcessPlanResult:
    """Итог анализа: семейство, заготовка и упорядоченный маршрут КТЭ."""

    part_family: str
    needs_reposition: bool
    recommended_aux_codes: tuple[str, ...]
    features: tuple[RecognizedFeature, ...] = field(default_factory=tuple)
    stock_diameter_mm: float | None = None
    stock_length_mm: float | None = None
    stock_box_mm: tuple[float, float, float] | None = None
    blank_volume_mm3: float = 0.0
    net_volume_mm3: float = 0.0
    removed_volume_mm3: float = 0.0
    chamfer_count: int = 0
    groove_count: int = 0
    stock_center_xy: tuple[float, float] = (0.0, 0.0)
    stock_z_start_mm: float | None = None
    mesh_face_count: int | None = None
    mesh_face_limit: int | None = None
    gear: GearParameters | None = None
    bore_tolerance: str | None = None
    keyway_tolerance: str | None = None
    diagnostics: tuple[str, ...] = ()
    non_axial_faces: tuple[int, ...] = ()
    residual_step_order: int | None = None


def _binary_stl_triangle_count(data: bytes) -> int | None:
    if len(data) < 84:
        return None
    count = struct.unpack_from("<I", data, 80)[0]
    return count if 84 + count * 50 == len(data) else None


def count_stl_triangles(data: bytes) -> int:
    """Число треугольников в исходном порядке файла для проверки опор."""
    count = _binary_stl_triangle_count(data)
    return (
        count if count is not None else sum(1 for _ in _iter_ascii_stl_triangles(data))
    )


def parse_stl_triangles(data: bytes) -> list[Triangle]:
    """Треугольники из бинарного (84 + 50·n) либо ASCII STL.

    Бинарный формат превью OpenSCAD (--export-format binstl); ASCII —
    пользовательские файлы /scad/upload. Пустой список — парсинг не удался.
    """
    count = _binary_stl_triangle_count(data)
    if count is not None:
        out: list[Triangle] = []
        for offset in range(84, 84 + 50 * count, 50):
            vals = struct.unpack_from("<12fH", data, offset)
            out.append(
                (
                    (vals[0], vals[1], vals[2]),
                    (
                        (vals[3], vals[4], vals[5]),
                        (vals[6], vals[7], vals[8]),
                        (vals[9], vals[10], vals[11]),
                    ),
                )
            )
        return out
    return list(_iter_ascii_stl_triangles(data))


def _iter_ascii_stl_triangles(data: bytes) -> Iterator[Triangle]:
    """ASCII STL: строки vertex/facet normal группируются по 3 вершины."""
    normal: tuple[float, float, float] | None = None
    vertices: list[tuple[float, float, float]] = []
    for raw in data.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        low = line.lower()
        if low.startswith("facet normal"):
            numbers = [float(v) for v in low.split()[2:5]]
            normal = (numbers[0], numbers[1], numbers[2])
            vertices = []
        elif low.startswith("vertex") and normal is not None:
            parts = [float(v) for v in low.split()[1:4]]
            vertices.append((parts[0], parts[1], parts[2]))
            if len(vertices) == 3:
                yield normal, tuple(vertices)
                normal, vertices = None, []


def _tri_area(verts: Sequence[tuple[float, float, float]]) -> float:
    ax = verts[1][0] - verts[0][0]
    ay = verts[1][1] - verts[0][1]
    az = verts[1][2] - verts[0][2]
    bx = verts[2][0] - verts[0][0]
    by = verts[2][1] - verts[0][1]
    bz = verts[2][2] - verts[0][2]
    cx = ay * bz - az * by
    cy = az * bx - ax * bz
    cz = ax * by - ay * bx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


def _cluster_radii(radii: Sequence[float]) -> list[float]:
    """Кластеры радиусов одного Z-слоя (цепочка с шагом _CLUSTER_GAP_MM).

    В слое «колеса» одновременно встречаются стенки ступицы и обода,
    центрального отверстия и кольцевой выточки — медиана слоя выбирала бы
    случайный контур («зебра» расточек), поэтому контуры разделяются по
    радиальным кластерам, а не усредняются.
    """
    if not radii:
        return []
    ordered = sorted(radii)
    groups: list[list[float]] = [[ordered[0]]]
    for radius in ordered[1:]:
        if radius - groups[-1][-1] <= _CLUSTER_GAP_MM:
            groups[-1].append(radius)
        else:
            groups.append([radius])
    return [sum(group) / len(group) for group in groups]


def _radius_at_z(
    verts: Sequence[tuple[float, float, float]],
    radii: Sequence[float],
    z: float,
) -> float:
    """Радиус стенки на высоте z: линейная интерполяция по рёбрам грани.

    Вертикальная цилиндрическая стенка даёт точный радиус вершин, а
    наклонная (пологое сопряжение) — радиус сечения в этой точке, а не
    усреднённый центроид грани.
    """
    crossings: list[float] = []
    for k in range(3):
        k2 = (k + 1) % 3
        d1 = verts[k][2] - z
        d2 = verts[k2][2] - z
        if d1 < 0.0 < d2 or d2 < 0.0 < d1:
            t = d1 / (d1 - d2)
            crossings.append(radii[k] + t * (radii[k2] - radii[k]))
    if crossings:
        return sum(crossings) / len(crossings)
    nearest = min(range(3), key=lambda k: abs(verts[k][2] - z))
    return radii[nearest]


def _fill_wall_bins(
    bins: list[list[float]],
    verts: Sequence[tuple[float, float, float]],
    min_z: float,
    bin_size: float,
    center_xy: tuple[float, float] = (0.0, 0.0),
) -> None:
    """Точное сечение стенки: радиусы в бины, чьи ЦЕНТРЫ лежат в Z-грани.

    Срез на центре бина вместо накопления всех граней диапазона убирает
    две систематические ошибки гистограммного сбора: смещение радиуса
    центроида веерного треугольника внутрь хорды (~0.2%) и попадание
    одной стенки в оба граничных слоя на стыках ступеней («зебру» из
    1-мм фрагментов). Совпадающие контуры (например Ø40 в Ø40)
    различаются направлением нормали самой грани, как и раньше.
    """
    for index, radius in _wall_samples(verts, len(bins), min_z, bin_size, center_xy):
        bins[index].append(radius)


def _wall_samples(
    verts: Sequence[tuple[float, float, float]],
    bin_count: int,
    min_z: float,
    bin_size: float,
    center_xy: tuple[float, float],
) -> Iterator[tuple[int, float]]:
    z_lo = min(v[2] for v in verts)
    z_hi = max(v[2] for v in verts)
    b_lo = max(math.ceil((z_lo - min_z) / bin_size - 0.5 - 1e-9), 0)
    b_hi = min(math.floor((z_hi - min_z) / bin_size - 0.5 + 1e-9), bin_count - 1)
    if b_lo > b_hi:
        return
    x, y = center_xy
    radii = [math.hypot(v[0] - x, v[1] - y) for v in verts]
    vertical = max(radii) - min(radii) < 1e-6
    for b in range(b_lo, b_hi + 1):
        center = min_z + (b + 0.5) * bin_size
        yield b, radii[0] if vertical else _radius_at_z(verts, radii, center)


def _wall_sectors(
    verts: Sequence[tuple[float, float, float]], center_xy: tuple[float, float]
) -> int:
    center_x, center_y = center_xy
    angles = [math.atan2(y - center_y, x - center_x) for x, y, _ in verts]
    reference = angles[0]
    offsets = [(angle - reference + math.pi) % math.tau - math.pi for angle in angles]
    start, stop = min(offsets) + reference, max(offsets) + reference
    if stop - start > math.pi / 2:
        return 0
    scale = _AXIAL_SECTORS / math.tau
    mask = 0
    for sector in range(math.floor(start * scale), math.floor(stop * scale) + 1):
        mask |= 1 << (sector % _AXIAL_SECTORS)
    return mask


def _supported_inner_walls(
    layers: list[list[tuple[float, int, int]]],
) -> tuple[list[list[float]], set[int]]:
    """Внутренняя осевая стенка должна охватывать ось на одном радиусе.

    Группа наклонённых к центру граней бокового окна образует несколько
    дуг в разных радиальных полосах и не создаёт концентрического отверстия.
    """
    result: list[list[float]] = []
    accepted_faces: set[int] = set()
    for layer in layers:
        ordered = sorted(layer)
        radii: list[float] = []
        start = 0
        while start < len(ordered):
            base = ordered[start][0]
            limit = base + max(0.25, base * 0.012)
            end = start
            mask = 0
            while end < len(ordered) and ordered[end][0] <= limit:
                mask |= ordered[end][1]
                end += 1
            if mask.bit_count() >= _MIN_AXIAL_SECTORS:
                radii.extend(radius for radius, _, _ in ordered[start:end])
                accepted_faces.update(face for _, _, face in ordered[start:end])
            start = end
        result.append(radii)
    return result, accepted_faces


def _layer_enlargements(
    outer_clusters: Sequence[float], inner_clusters: Sequence[float]
) -> tuple[tuple[float, float, bool], ...]:
    """Расширения отверстия в слое: (Ø расширения, Ø границы, от стенки).

    Граница расширения — ближайший МАТЕРИАЛЬНЫЙ контур под ним: стенка
    центрального отверстия (расточка/цековка Ø55→Ø65) либо наружная
    стенка ступицы (кольцевая выточка между ступицей Ø88 и ободом
    Ø202…204). Объём расширения считается кольцом от этой границы, а не
    цилиндром от оси — ступица не вычитается дважды. Кластеры отсорти-
    рованы по возрастанию, поэтому границы ищутся двумя указателями
    за один линейный проход (O(K), не O(K²)).
    """
    if len(inner_clusters) < 2:
        return ()
    base_r = inner_clusters[0]
    out: list[tuple[float, float, bool]] = []
    outer_idx = 0
    inner_idx = 0
    for r_c in inner_clusters[1:]:
        if r_c <= base_r + _ENL_MIN_STEP_MM:
            continue
        limit = r_c - _ENL_MIN_STEP_MM
        while outer_idx < len(outer_clusters) and outer_clusters[outer_idx] < limit:
            outer_idx += 1
        while inner_idx < len(inner_clusters) and inner_clusters[inner_idx] < limit:
            inner_idx += 1
        best_outer = outer_clusters[outer_idx - 1] if outer_idx > 0 else 0.0
        best_inner = inner_clusters[inner_idx - 1] if inner_idx > 0 else 0.0
        from_outer = best_outer > best_inner + 0.3
        boundary = max(best_outer, best_inner)
        out.append((round(r_c * 2.0, 1), round(boundary * 2.0, 1), from_outer))
    return tuple(out)


@dataclass
class _Interval:
    """Z-интервал с постоянным набором контуров.

    outer_d — максимальный наружный Ø слоя (обод, а не ступица);
    bore_d — минимальный внутренний Ø (центральное отверстие);
    enlargements — расширения отверстия (расточки/кольцевые выточки).
    """

    z_start: float
    z_end: float
    outer_d: float
    bore_d: float
    enlargements: tuple[tuple[float, float, bool], ...]

    @property
    def length(self) -> float:
        return self.z_end - self.z_start

    @property
    def center_z(self) -> float:
        return (self.z_start + self.z_end) / 2.0


def _bins_to_intervals(
    outer_r_bins: list[list[float]],
    inner_r_bins: list[list[float]],
    min_z: float,
    bin_size: float,
    min_length: float,
) -> list[_Interval]:
    """Z-слои -> интервалы: радиальные кластеры + склейка одинаковых сечений."""
    merged: list[_Interval] = []
    for i, (outer_radii, inner_radii) in enumerate(
        zip(outer_r_bins, inner_r_bins, strict=True)
    ):
        outer_clusters = _cluster_radii(outer_radii)
        inner_clusters = _cluster_radii(inner_radii)
        outer_d = round(outer_clusters[-1] * 2.0, 1) if outer_clusters else 0.0
        bore_d = round(inner_clusters[0] * 2.0, 1) if inner_clusters else 0.0
        enl = _layer_enlargements(outer_clusters, inner_clusters)
        z_s = round(min_z + i * bin_size, 1)
        z_e = round(z_s + bin_size, 1)
        prev = merged[-1] if merged else None
        if (
            prev is not None
            and abs(prev.z_end - z_s) <= bin_size * 1.5
            and abs(prev.outer_d - outer_d) <= 0.4
            and abs(prev.bore_d - bore_d) <= 0.4
            and len(prev.enlargements) == len(enl)
            and all(
                abs(pe[0] - ce[0]) <= 0.4
                and abs(pe[1] - ce[1]) <= 0.4
                and pe[2] == ce[2]
                for pe, ce in zip(prev.enlargements, enl, strict=True)
            )
        ):
            prev.z_end = z_e
        else:
            merged.append(_Interval(z_s, z_e, outer_d, bore_d, enl))
    return [iv for iv in merged if iv.length >= min_length]


def _chain_by_diameter(values: Sequence[float], tol: float) -> list[list[int]]:
    """Индексы values, сцепленные по возрастанию в группы близких диаметров.

    Консолидация одноимённых Ø (GROUP BY round(diameter)) с допуском:
    выточка Ø202…204 остаётся ОДНИМ переходом, а не «зеброй» ступеней.
    """
    order = sorted(range(len(values)), key=lambda i: values[i])
    groups: list[list[int]] = []
    for idx in order:
        if groups and values[idx] - values[groups[-1][-1]] <= tol:
            groups[-1].append(idx)
        else:
            groups.append([idx])
    return groups


def _group_stats(members: Sequence[_Interval]) -> tuple[float, float, float, float]:
    """Статистики группы интервалов отверстий: (средний Ø, Σ длин, z_min, z_max)."""
    return (
        sum(iv.bore_d for iv in members) / len(members),
        sum(iv.length for iv in members),
        min(iv.z_start for iv in members),
        max(iv.z_end for iv in members),
    )


def _is_continuous_span(
    spans: Sequence[tuple[float, float]], tol: float, min_z: float, max_z: float
) -> bool:
    """Покрытие [min_z, max_z] БЕЗ РАЗРЫВОВ (gap <= tol).

    Две глухие расточки одного Ø с двух торцов с перемычкой — НЕ сквозное:
    размах обманчив, проверяется непрерывность соседних интервалов.
    """
    ordered = sorted(spans)
    if not ordered:
        return False
    if ordered[0][0] > min_z + tol or ordered[-1][1] < max_z - tol:
        return False
    return all(
        ordered[k + 1][0] - ordered[k][1] <= tol for k in range(len(ordered) - 1)
    )


def _los_layer_matrix(
    outer_r_bins: Sequence[Sequence[float]],
    inner_r_bins: Sequence[Sequence[float]],
) -> list[tuple[float, tuple[float, ...]]]:
    """Per-слойная матрица видимости: (радиус центральной пустоты, границы).

    Границы — объединённые кластеры слоя ПО УБЫВАНИЮ радиуса; металл и
    пустота чередуются от наружного контура внутрь. Матрица переисполь-
    зуется для всех проверок прямой видимости инструмента (O(слоёв)).
    """
    matrix: list[tuple[float, tuple[float, ...]]] = []
    for outer_r, inner_r in zip(outer_r_bins, inner_r_bins, strict=True):
        inner_clusters = _cluster_radii(inner_r)
        bounds = tuple(
            sorted(
                {*inner_clusters, *_cluster_radii(outer_r)},
                reverse=True,
            )
        )
        matrix.append((inner_clusters[0] if inner_clusters else 0.0, bounds))
    return matrix


def _los_band_blocked(bounds: Sequence[float], r_in: float, r_out: float) -> bool:
    """Металл слоя пересекает кольцо (r_in, r_out) с допуском инструмента."""
    lo = r_in + _LOS_RADIUS_TOL_MM
    hi = r_out - _LOS_RADIUS_TOL_MM
    if hi <= lo:
        return False
    for k in range(len(bounds) - 1):
        if k % 2:
            continue  # нечётные области от наружного контура — пустота
        if bounds[k] - bounds[k + 1] < 0.5:
            continue  # щель тесселяции на стыке совпадающих контуров
        if bounds[k] > lo and bounds[k + 1] < hi:
            return True
    return False


def _los_side(
    *,
    layers: Sequence[tuple[float, tuple[float, ...]]],
    bin_size: float,
    min_z: float,
    z_mid: float,
    z_lo: float,
    z_hi: float,
    radius: float,
    r_in: float = 0.0,
) -> int:
    """Сторона обработки полости по прямой видимости инструмента.

    Полость доступна со стороны 1 (сверху, +Z), если во всех слоях ВЫШЕ
    неё центральная пустота не уже радиуса инструмента (для кольцевой
    выточки — её кольцо свободно от металла); иначе проверяется сторона 2
    (низ, −Z); полость, замкнутая с обеих сторон, распределяется по
    центру Z, как раньше. Заменяет деление по Z_mid: глубокая ступенчатая
    расточка сверху остаётся в одном установе, даже если её нижняя
    ступень ниже середины детали.
    """
    ring = r_in > 0.0
    for side in (1, 2):
        clear = True
        for i, (void_r, bounds) in enumerate(layers):
            z_c = min_z + (i + 0.5) * bin_size
            if side == 1 and z_c <= z_hi + _LOS_Z_TOL_MM:
                continue
            if side == 2 and z_c >= z_lo - _LOS_Z_TOL_MM:
                continue
            blocked = (
                _los_band_blocked(bounds, r_in, radius)
                if ring
                else void_r + _LOS_RADIUS_TOL_MM < radius
            )
            if blocked:
                clear = False
                break
        if clear:
            return side
    return 1 if (z_lo + z_hi) / 2.0 >= z_mid else 2


def _is_groove(steps: Sequence[_Interval], idx: int) -> bool:
    """Узкая ступень, зажатая между бо́льшими диаметрами — канавка/проточка."""
    step = steps[idx]
    if step.length > _GROOVE_MAX_LEN_MM:
        return False
    has_left = idx > 0 and steps[idx - 1].outer_d > step.outer_d + 0.5
    has_right = idx + 1 < len(steps) and steps[idx + 1].outer_d > step.outer_d + 0.5
    return has_left and has_right


def _count_chamfers(conical: Sequence[tuple[float, float]], bin_size: float) -> int:
    """Количество фасок: кластеры конических граней короче 3 мм по Z."""
    if not conical:
        return 0
    ordered = sorted(conical, key=lambda item: item[0])
    count = 1
    cluster_start = ordered[0][0]
    prev_z = ordered[0][0]
    for z, _area in ordered[1:]:
        if z - prev_z > bin_size * 2.0:
            if prev_z - cluster_start < _CHAMFER_MAX_LEN_MM:
                count += 1
            cluster_start = z
        prev_z = z
    if prev_z - cluster_start >= _CHAMFER_MAX_LEN_MM:
        count -= 1
    return max(count, 0)


def _classify_family(
    *,
    morphology: str | None,
    axial_cv: float | None,
    total_area: float,
    axial_area: float,
    side_area: float,
    outer_cyl_area: float,
    opposite_pair_share: float,
) -> str:
    """Семейство детали: токарная (rod) или корпусная/плитная (plate).

    Приоритет — морфология существующего детектора (радужное сечение);
    собственная эвристика (§6 ТЗ): плоские торцы >65% площади, боковой
    контур призматический (антипараллельные пики углов нормалей — у
    цилиндра/гексагона нормали распределены равномерно) => plate.
    """
    if morphology == MORPHOLOGY_TURNING:
        return PART_FAMILY_ROD
    if morphology == MORPHOLOGY_MILLING:
        return PART_FAMILY_PLATE
    if axial_cv is not None and axial_cv < ROTATIONAL_SECTION_CV:
        return PART_FAMILY_ROD
    if total_area <= 0.0 or side_area <= 0.0:
        return PART_FAMILY_PLATE
    axial_share = axial_area / total_area
    outer_share = outer_cyl_area / side_area
    if axial_share > 0.65:
        return PART_FAMILY_PLATE
    if opposite_pair_share > 0.25:
        return PART_FAMILY_PLATE
    if outer_share > 0.60:
        return PART_FAMILY_ROD
    return PART_FAMILY_PLATE


def analyze_triangles_and_build_route(
    triangles: Iterable[Triangle],
    *,
    v_net_mm3: float,
    axial_cv: float | None = None,
    morphology: str | None = None,
    z_step_bin_mm: float = 1.0,
    round_stock: RoundStock | None = None,
) -> ProcessPlanResult:
    """Анализирует треугольники STL и строит технологический маршрут.

    axial_cv/morphology — связка с существующим детектором (радужное
    сечение trimesh); без них работает собственная эвристика площадей.
    """
    tri_list = list(triangles)
    if not tri_list:
        raise ValueError("STL не содержит треугольников")

    # Проход 1: габариты (нужен центроид XY bbox для внешних/внутренних
    # стенок плиты)
    min_x = min(v[0] for _, verts in tri_list for v in verts)
    max_x = max(v[0] for _, verts in tri_list for v in verts)
    min_y = min(v[1] for _, verts in tri_list for v in verts)
    max_y = max(v[1] for _, verts in tri_list for v in verts)
    min_z = min(v[2] for _, verts in tri_list for v in verts)
    max_z = max(v[2] for _, verts in tri_list for v in verts)
    center_x = (min_x + max_x) / 2.0
    center_y = (min_y + max_y) / 2.0
    round_center = (center_x, center_y) if round_stock is not None else (0.0, 0.0)
    part_length = max(max_z - min_z, 0.1)

    num_bins = max(int(math.ceil(part_length / z_step_bin_mm)), 1)
    outer_r_bins: list[list[float]] = [[] for _ in range(num_bins)]
    inner_samples: list[list[tuple[float, int, int]]] = [[] for _ in range(num_bins)]
    inward_faces: list[tuple[int, float, float]] = []
    conical: list[tuple[float, float]] = []  # (z центра, площадь)
    # Гистограмма углов боковых нормалей (12 секторов по 30°): пара
    # антипараллельных пиков — призматический контур (плита/квадрат)
    normal_histogram = [0.0] * 12
    total_area = 0.0
    axial_area = 0.0
    top_area = 0.0
    side_area = 0.0
    outer_cyl_area = 0.0
    inner_side_area = 0.0
    bottom_chamfer_area = 0.0
    non_axial_area = 0.0
    non_axial_faces: list[int] = []
    non_axial_z_bounds = [max_z, min_z]

    # Проход 2: нормально-осевая кластеризация
    for face, (normal, verts) in enumerate(tri_list):
        nx, ny, nz = normal
        area = _tri_area(verts)
        if area < 1e-6:
            continue
        cx = (verts[0][0] + verts[1][0] + verts[2][0]) / 3.0
        cy = (verts[0][1] + verts[1][1] + verts[2][1]) / 3.0
        cz = (verts[0][2] + verts[1][2] + verts[2][2]) / 3.0
        dx, dy = cx - round_center[0], cy - round_center[1]
        r = math.hypot(dx, dy)
        radial_dot = 0.0
        if r > 1e-3:
            radial_dot = nx * (dx / r) + ny * (dy / r)
        # Коллинеарность ПРОЕКЦИИ нормали на XY с радиус-вектором: для
        # конических поверхностей (фасок) полный radial_dot занижен
        # наклоном (cos 45° ~ 0.707), проекция же коллинеарна радиусу
        n_xy_len = math.hypot(nx, ny)
        radial_dot_xy = radial_dot / n_xy_len if n_xy_len > 1e-9 else 0.0

        total_area += area
        if cz > max_z - 0.5:
            top_area += area

        if abs(nz) > _FLAT_NZ:
            axial_area += area
        elif abs(nz) < _SIDE_NZ:
            side_area += area
            phi_bin = int((math.degrees(math.atan2(ny, nx)) + 360.0) % 360.0) // 30
            normal_histogram[phi_bin % 12] += area
            if radial_dot > _RADIAL_DOT:
                outer_cyl_area += area
                _fill_wall_bins(outer_r_bins, verts, min_z, z_step_bin_mm, round_center)
            elif radial_dot < -_RADIAL_DOT:
                inward_faces.append((face, area, cz))
                sectors = _wall_sectors(verts, round_center)
                if sectors:
                    for index, radius in _wall_samples(
                        verts, num_bins, min_z, z_step_bin_mm, round_center
                    ):
                        inner_samples[index].append((radius, sectors, face))
            else:
                non_axial_area += area
                non_axial_faces.append(face)
                non_axial_z_bounds[0] = min(non_axial_z_bounds[0], cz)
                non_axial_z_bounds[1] = max(non_axial_z_bounds[1], cz)
            # Плита: стенки отверстий/карманов направлены к центроиду
            # bbox (выпуклый внешний контур от него наружу)
            if (nx * (cx - center_x) + ny * (cy - center_y)) < 0.0:
                inner_side_area += area
        elif abs(radial_dot_xy) > _OUTER_DOT:
            # Конические поверхности вращения: фаски (короткие) / конусы
            conical.append((cz, area))
            if cz < min_z + _BOTTOM_CHAMFER_ZONE_MM:
                bottom_chamfer_area += area
        elif abs(nz) < _FLAT_NZ:
            non_axial_area += area
            non_axial_faces.append(face)
            non_axial_z_bounds[0] = min(non_axial_z_bounds[0], cz)
            non_axial_z_bounds[1] = max(non_axial_z_bounds[1], cz)

    opposite_pair_share = 0.0
    if side_area > 0.0:
        shares = [value / side_area for value in normal_histogram]
        opposite_pair_share = max(
            min(shares[i], shares[(i + 6) % 12]) for i in range(12)
        )
    part_family = _classify_family(
        morphology=morphology,
        axial_cv=axial_cv,
        total_area=total_area,
        axial_area=axial_area,
        side_area=side_area,
        outer_cyl_area=outer_cyl_area,
        opposite_pair_share=opposite_pair_share,
    )
    chamfer_count = _count_chamfers(conical, z_step_bin_mm)

    if part_family == PART_FAMILY_ROD:
        inner_r_bins, axial_faces = _supported_inner_walls(inner_samples)
        for face, area, cz in inward_faces:
            if face not in axial_faces:
                non_axial_area += area
                non_axial_faces.append(face)
                non_axial_z_bounds[0] = min(non_axial_z_bounds[0], cz)
                non_axial_z_bounds[1] = max(non_axial_z_bounds[1], cz)
        if round_stock is not None and (
            part_length > round_stock.after_saw_length_mm
            or any(
                math.hypot(x - center_x, y - center_y) > round_stock.diameter_mm / 2
                for _, verts in tri_list
                for x, y, _ in verts
            )
        ):
            raise ValueError("Модель не помещается в заготовку, выбранную для сметы.")
        plan = _build_rod_route(
            outer_r_bins=outer_r_bins,
            inner_r_bins=inner_r_bins,
            min_z=min_z,
            z_step_bin_mm=z_step_bin_mm,
            part_length=part_length,
            extents=(
                max_x - min_x,
                max_y - min_y,
                max_z - min_z,
            ),
            non_axial_area=non_axial_area,
            non_axial_z_bounds=non_axial_z_bounds,
            chamfer_count=chamfer_count,
            v_net_mm3=v_net_mm3,
            round_stock=round_stock,
            stock_center_xy=round_center,
        )
        return replace(plan, non_axial_faces=tuple(non_axial_faces))
    return _build_plate_route(
        min_z=min_z,
        max_z=max_z,
        extents=(
            max_x - min_x,
            max_y - min_y,
            max_z - min_z,
        ),
        top_area=top_area,
        inner_side_area=inner_side_area,
        bottom_chamfer_area=bottom_chamfer_area,
        non_axial_area=non_axial_area,
        v_net_mm3=v_net_mm3,
    )


@dataclass
class _EnlGroup:
    """Сгруппированное расширение отверстия (расточка/кольцевая выточка)."""

    side: int  # 1 — выше Z_mid, 2 — ниже
    through_like: bool  # на всю длину — обрабатывается в Установе 1
    d: float
    d_in: float
    from_outer: bool  # граница — наружная стенка ступицы (кольцевая выточка)
    z_lo: float
    z_hi: float
    length: float
    volume: float


@dataclass
class _InnerPass:
    """Внутренний переход (сверление/растачивание) для сборки маршрута."""

    setup_number: int
    operation_code: str
    sort_d: float
    title: str
    length: float
    volume: float
    z_lo: float
    z_hi: float
    inner_d: float = 0.0  # Ø границы расточки (кольцо от него, не от оси)


def _build_rod_route(
    *,
    outer_r_bins: list[list[float]],
    inner_r_bins: list[list[float]],
    min_z: float,
    z_step_bin_mm: float,
    part_length: float,
    extents: tuple[float, float, float],
    non_axial_area: float,
    non_axial_z_bounds: list[float],
    chamfer_count: int,
    v_net_mm3: float,
    round_stock: RoundStock | None,
    stock_center_xy: tuple[float, float],
) -> ProcessPlanResult:
    """Токарный маршрут по контурным профилям слоёв («Итоги по расчету операций», §4).

    Три правила против геометрических ошибок: наружный контур слоя —
    максимальный радиальный кластер (точение Ø88 только на вылете
    ступицы, обод не «срезается»); объёмы расширений — кольца от
    ближайшей материальной границы (ступица не вычитается дважды);
    сторона глухих элементов — по прямой видимости инструмента
    (Line-of-Sight, не по Z_mid), одинаковые Ø консолидируются,
    черновое точение — от большего Ø к меньшему, внутренние переходы —
    от меньшего Ø к большему.
    """
    intervals = _bins_to_intervals(
        outer_r_bins, inner_r_bins, min_z, z_step_bin_mm, _MIN_STEP_LEN_MM
    )
    max_z = min_z + part_length
    z_mid = min_z + part_length / 2.0
    los_layers = _los_layer_matrix(outer_r_bins, inner_r_bins)

    def _cavity_side(z_lo: float, z_hi: float, radius: float, r_in: float = 0.0) -> int:
        return _los_side(
            layers=los_layers,
            bin_size=z_step_bin_mm,
            min_z=min_z,
            z_mid=z_mid,
            z_lo=z_lo,
            z_hi=z_hi,
            radius=radius,
            r_in=r_in,
        )

    outer_ivs = [iv for iv in intervals if iv.outer_d > 0.0]
    max_outer_d = max((iv.outer_d for iv in outer_ivs), default=20.0)
    # Заготовка: ось вращения — по поперечной паре габаритов (лежачий вал
    # с осью X/Y: радиальные бины от оси Z дают «Ø» длиной с вал — инцидент
    # «червяк вдоль X»); размеры из фактических extents, зоны маршрута
    # остаются Z-контрактом (страж баланса такую деталь отклоняет).
    axis = rotation_axis_by_extents(extents)
    if round_stock is not None:
        stock_d = round_stock.diameter_mm
        stock_l = round_stock.purchase_length_mm
        v_blank = round_stock.volume_mm3(stock_l)
        axis_part_length = part_length
    elif axis == "z":
        stock_d, stock_l, v_blank = rotation_blank_mm3(max_outer_d, part_length)
        axis_part_length = part_length
    else:
        axis_idx = {"x": 0, "y": 1, "z": 2}[axis]
        d_part = max(e for i, e in enumerate(extents) if i != axis_idx)
        stock_d, stock_l, v_blank = rotation_blank_mm3(d_part, extents[axis_idx])
        axis_part_length = extents[axis_idx]
    # Торцевой припуск заготовки (Ø_stock × (L_заг − L_дет)) закрывается
    # ЯВНЫМИ переходами подрезки торца: половина на верхний, половина на
    # нижний (нижний — кольцо: сквозное отверстие к моменту подрезки уже
    # просверлено насквозь заготовки). Без этих переходов припусковый
    # металл оседал в остатке баланса и размазывался калибровкой
    before_facing_length = (
        round_stock.after_saw_length_mm if round_stock is not None else stock_l
    )
    facing_allowance = max(0.0, (before_facing_length - axis_part_length) / 2.0)
    blank_z_min = min_z - facing_allowance
    blank_z_max = max_z + facing_allowance
    stock_z_start = blank_z_min - round_stock.saw_kerf_mm if round_stock else None
    # Продление крайних наружных интервалов до границ детали: конусные
    # фаски/галтели (0.35 <= |nz| <= 0.92) не дают цилиндрических стенок,
    # из-за чего торцы ступицы выпадали из покрытия зон и их металл
    # оседал в остатке стража
    if outer_ivs:
        first, last = outer_ivs[0], outer_ivs[-1]
        if 0.0 < first.z_start - min_z <= _END_GAP_MAX_MM:
            first.z_start = min_z
        if 0.0 < max_z - last.z_end <= _END_GAP_MAX_MM:
            last.z_end = max_z

    groove_idx = {idx for idx in range(len(outer_ivs)) if _is_groove(outer_ivs, idx)}
    groove_count = len(groove_idx)

    # Переворот I: Ø убывает с обоих концов от Dmax
    outer_reposition = False
    if len(outer_ivs) >= 2:
        peak = max(range(len(outer_ivs)), key=lambda i: outer_ivs[i].outer_d)
        has_left = any(iv.outer_d < max_outer_d - 0.5 for iv in outer_ivs[:peak])
        has_right = any(iv.outer_d < max_outer_d - 0.5 for iv in outer_ivs[peak + 1 :])
        outer_reposition = has_left and has_right

    # --- Центральное отверстие: сквозное (Установ 1) / глухие (по LoS) ---
    bore_ivs = [iv for iv in intervals if iv.bore_d > 0.0]
    blind_groups: list[tuple[int, list[_Interval]]] = []
    candidate_blind: list[list[_Interval]] = []
    through_d = 0.0
    through: tuple[float, float, float, float] | None = None  # (d, L, z_lo, z_hi)
    if bore_ivs:
        covering: list[list[_Interval]] = []
        for group in _chain_by_diameter(
            [iv.bore_d for iv in bore_ivs], _CONSOLIDATE_D_MM
        ):
            members = [bore_ivs[i] for i in group]
            spans = [(iv.z_start, iv.z_end) for iv in members]
            if _is_continuous_span(spans, _THROUGH_EDGE_TOL_MM * 2.0, min_z, max_z):
                covering.append(members)
            else:
                candidate_blind.append(members)
        if covering:
            # Сквозное — группа минимального Ø с непрерывным покрытием
            members = min(covering, key=_group_stats)
            through = _group_stats(members)
            through_d = through[0]
            candidate_blind.extend(ms for ms in covering if ms is not members)

    # Глухой интервал, смежный со сквозной по Z (торцевой фрагмент той же
    # расточки) — не сплошной металл: считаем кольцом от Ø сквозного,
    # без ложного предварительного сверления в уже просверлённую деталь
    solid_blind_ivs: list[_Interval] = []
    for members in candidate_blind:
        for iv in members:
            adjacent = (
                through is not None
                and iv.bore_d > through_d + 0.5
                and (
                    abs(iv.z_start - through[3]) <= _THROUGH_EDGE_TOL_MM
                    or abs(through[2] - iv.z_end) <= _THROUGH_EDGE_TOL_MM
                )
            )
            if adjacent:
                iv.enlargements = (
                    *iv.enlargements,
                    (round(iv.bore_d, 1), round(through_d, 1), False),
                )
            else:
                solid_blind_ivs.append(iv)
    # Сплошные глухие — по сторонам прямой видимости (переворот!),
    # внутри стороны — консолидация одинаковых Ø
    blind_by_side: dict[int, list[_Interval]] = {}
    for iv in solid_blind_ivs:
        side = _cavity_side(iv.z_start, iv.z_end, iv.bore_d / 2.0)
        blind_by_side.setdefault(side, []).append(iv)
    for side, side_ivs in sorted(blind_by_side.items()):
        for group in _chain_by_diameter(
            [iv.bore_d for iv in side_ivs], _CONSOLIDATE_D_MM
        ):
            blind_groups.append((side, [side_ivs[i] for i in group]))

    # --- Расширения отверстий: цековки и кольцевые выточки ---
    enl_items: list[tuple[float, float, float, float, bool]] = []
    for iv in intervals:
        for d_c, d_in, from_outer in iv.enlargements:
            enl_items.append((iv.z_start, iv.z_end, d_c, d_in, from_outer))
    enl_groups: list[_EnlGroup] = []
    for d_group in _chain_by_diameter([it[2] for it in enl_items], _CONSOLIDATE_D_MM):
        d_items = [enl_items[i] for i in d_group]
        for b_group in _chain_by_diameter([it[3] for it in d_items], _CONSOLIDATE_D_MM):
            enl_members = [d_items[i] for i in b_group]
            # «На всю длину» = непрерывное покрытие [min_z, max_z], а не
            # просто размах: две цековки на торцах с перемычкой посередине —
            # РАЗНЫЕ односторонние расточки (верхняя/нижняя), а не одна
            spans = sorted((it[0], it[1]) for it in enl_members)
            continuous = all(
                spans[k + 1][0] - spans[k][1] <= _THROUGH_EDGE_TOL_MM * 2.0
                for k in range(len(spans) - 1)
            )
            through_like = (
                continuous
                and min(it[0] for it in enl_members) <= min_z + _THROUGH_EDGE_TOL_MM
                and max(it[1] for it in enl_members) >= max_z - _THROUGH_EDGE_TOL_MM
            )
            # Сторона каждого фрагмента считается ОДИН раз — и для списка
            # сторон, и для фильтра (рассинхрон копий дал бы пустые группы).
            # Кольцевая выточка проверяется своим кольцом (r_in..r_out),
            # центральная расточка — проходом инструмента через Ø границы
            side_pairs = [
                (
                    _cavity_side(
                        it[0],
                        it[1],
                        it[2] / 2.0,
                        r_in=(it[3] / 2.0 if it[4] else 0.0),
                    ),
                    it,
                )
                for it in enl_members
            ]
            sides = [1] if through_like else sorted({s for s, _ in side_pairs})
            for side in sides:
                side_items = (
                    enl_members
                    if through_like
                    else [it for s, it in side_pairs if s == side]
                )
                enl_groups.append(
                    _EnlGroup(
                        side=side,
                        through_like=through_like,
                        d=sum(it[2] for it in side_items) / len(side_items),
                        d_in=sum(it[3] for it in side_items) / len(side_items),
                        from_outer=(
                            sum(1 for it in side_items if it[4]) > len(side_items) / 2.0
                        ),
                        z_lo=min(it[0] for it in side_items),
                        z_hi=max(it[1] for it in side_items),
                        length=sum(it[1] - it[0] for it in side_items),
                        volume=sum(
                            math.pi / 4.0 * (it[2] ** 2 - it[3] ** 2) * (it[1] - it[0])
                            for it in side_items
                        ),
                    )
                )

    # Переворот II: ЛЮБОЙ внутренний элемент стороны 2 (−Z) недостижим
    # резцом сверху — переворот обязателен и для односторонних нижних
    # глухих расточек (открыты с нижнего торца), не только когда глухие
    # есть с обеих сторон (стороны уже посчитаны при разбиении групп —
    # один источник истины)
    inner_sides: set[int] = {side for side, _ in blind_groups}
    inner_sides.update(g.side for g in enl_groups if not g.through_like)
    needs_reposition = outer_reposition or 2 in inner_sides

    def _setup_of_side(side: int) -> int:
        return side if needs_reposition else 1

    # --- Черновое точение: проходы по убыванию Ø («снаружи внутрь») ---
    # Значение группы = MAX Ø членов (не среднее): маркер прохода никогда
    # не подрезает реальную поверхность крупного члена кластера (инцидент
    # КП «Червяк»: Ø23,4 через шейку Ø25/резьбу M24 «обрезал» деталь)
    pass_value: dict[int, float] = {}
    if outer_ivs:
        for group in _chain_by_diameter(
            [iv.outer_d for iv in outer_ivs], _CONSOLIDATE_D_MM
        ):
            d_group_max = max(outer_ivs[i].outer_d for i in group)
            for i in group:
                pass_value[i] = d_group_max
    pass_values = sorted(set(pass_value.values()), reverse=True)

    setup_of: dict[int, int] = {}
    for i, iv in enumerate(outer_ivs):
        # Монотонная наружка точится продольно сверху одним установом
        # (даже если переворот нужен для нижних внутренних полостей);
        # деление по сторонам — только при внешнем перевороте (Ø убывает
        # с обоих концов от Dmax)
        setup_of[i] = _setup_of_side(
            1 if (not outer_reposition or iv.center_z >= z_mid) else 2
        )

    # Послойный учёт съёма: объём прохода = π/4·(stock² − d²)·ΔZ, где stock
    # перед проходом — предыдущее (бо́льшее) значение прохода либо Ø заготовки.
    # Канавки в черновые проходы НЕ входят: узкая проточка режется канавочным
    # резцом отдельным переходом (OP_GROOVING), а не продольным обдиристым.
    _RoughRow = tuple[
        int, float, float, float, float, float, float, tuple[tuple[float, float], ...]
    ]
    rough_rows: list[_RoughRow] = []
    for s in (1, 2) if needs_reposition else (1,):
        # Префиксные суммы по возрастанию Ø группы: цель прохода d — все
        # интервалы с группой <= d, их суммарная длина/зона читаются из
        # префикса за O(1) (без пересканирования всех интервалов на проход).
        # Ø заготовки целевого интервала перед проходом d равен предыдущему
        # значению прохода: бо́льшие проходы всегда его затрагивали.
        members_s = sorted(
            (pass_value[i], i, outer_ivs[i])
            for i in range(len(outer_ivs))
            if setup_of[i] == s and i not in groove_idx
        )
        if not members_s:
            continue
        prefix: list[tuple[float, float, float, int, int]] = []
        cum_len = 0.0
        z_lo_p, z_hi_p = math.inf, -math.inf
        for _group_val, i, iv in members_s:
            cum_len += iv.length
            z_lo_p = min(z_lo_p, iv.z_start)
            z_hi_p = max(z_hi_p, iv.z_end)
            prefix.append((cum_len, z_lo_p, z_hi_p, i, len(prefix) + 1))
        ptr = len(prefix) - 1
        prev_pass = stock_d
        for d_pass in pass_values:
            while ptr >= 0 and members_s[ptr][0] > d_pass + 0.001:
                ptr -= 1
            if ptr >= 0 and prev_pass > d_pass + 0.2:
                length, z_lo_t, z_hi_t, _last_idx, _count = prefix[ptr]
                vol = math.pi / 4.0 * (prev_pass**2 - d_pass**2) * length
                # Сегменты покрытия (прогоны СМЕЖНЫХ интервалов): пунктир
                # зоны не должен пересекать непокрытые участки (проход на
                # буртик «резал» червяк коннектором конверта — КП «Червяк»)
                covered = sorted(members_s[k][1] for k in range(ptr + 1))
                segments: list[tuple[float, float]] = []
                prev_idx_c = -2
                for idx_c in covered:
                    iv_c = outer_ivs[idx_c]
                    if segments and idx_c == prev_idx_c + 1:
                        segments[-1] = (
                            min(segments[-1][0], iv_c.z_start),
                            max(segments[-1][1], iv_c.z_end),
                        )
                    else:
                        segments.append((iv_c.z_start, iv_c.z_end))
                    prev_idx_c = idx_c
                if vol >= _MIN_CHIP_VOLUME_MM3:
                    rough_rows.append(
                        (
                            s,
                            d_pass,
                            prev_pass,
                            vol,
                            z_lo_t,
                            z_hi_t,
                            length,
                            tuple(segments),
                        )
                    )
                # мельче порога — тесселяционный шум, проход не выделяется
            prev_pass = d_pass

    # --- Внутренние переходы ---
    inner: list[_InnerPass] = []
    if through is not None:
        d_thr, l_thr, zl_thr, zh_thr = through
        # Сверло идёт сквозь ЗАГОТОВКУ (до подрезанных торцов): зона
        # сверления обязана покрыть торцевой припуск, иначе сердцевина
        # под торцом оседает в остатке баланса стража
        zl_thr = min(zl_thr, blank_z_min)
        zh_thr = max(zh_thr, blank_z_max)
        l_thr = zh_thr - zl_thr
        vol_thr = math.pi / 4.0 * d_thr * d_thr * l_thr
        if d_thr <= _BORE_DRILL_MAX_D_MM:
            inner.append(
                _InnerPass(
                    1,
                    OP_DRILLING,
                    d_thr,
                    f"Установ 1: Сквозное сверление Ø{d_thr:.1f} × {l_thr:.1f} мм",
                    l_thr,
                    vol_thr,
                    zl_thr,
                    zh_thr,
                )
            )
        else:
            # Расточной резец не врезается в сплошной металл: сначала
            # корпусное сверло (Ø до 50), остаток — кольцом в расточку
            d_drill = max(12.0, min(_THROUGH_DRILL_MAX_D_MM, d_thr - 3.0))
            inner.append(
                _InnerPass(
                    1,
                    OP_DRILLING,
                    d_drill,
                    f"Установ 1: Сквозное сверление Ø{d_drill:.1f} × {l_thr:.1f} мм",
                    l_thr,
                    math.pi / 4.0 * d_drill * d_drill * l_thr,
                    zl_thr,
                    zh_thr,
                )
            )
            inner.append(
                _InnerPass(
                    1,
                    OP_BORING,
                    d_thr,
                    f"Установ 1: Растачивание Ø{d_drill:.1f} → Ø{d_thr:.1f} мм",
                    l_thr,
                    math.pi / 4.0 * (d_thr * d_thr - d_drill * d_drill) * l_thr,
                    zl_thr,
                    zh_thr,
                    inner_d=d_drill,
                )
            )
    for side, members in blind_groups:
        d_b, l_b, z_lo, z_hi = _group_stats(members)
        setup_no = _setup_of_side(side)
        if d_b > _BORE_DRILL_MAX_D_MM:
            # Расточной резец не врезается в сплошной металл: сначала сверло
            d_drill = max(12.0, min(_BORE_DRILL_MAX_D_MM, d_b - _PRE_DRILL_MM))
            inner.append(
                _InnerPass(
                    setup_no,
                    OP_DRILLING,
                    d_drill,
                    (
                        f"Установ {setup_no}: Предварительное сверление "
                        f"Ø{d_drill:.1f} × {l_b:.1f} мм"
                    ),
                    l_b,
                    math.pi / 4.0 * d_drill * d_drill * l_b,
                    z_lo,
                    z_hi,
                )
            )
            inner.append(
                _InnerPass(
                    setup_no,
                    OP_BORING,
                    d_b,
                    f"Установ {setup_no}: Растачивание Ø{d_drill:.1f} → Ø{d_b:.1f} мм",
                    l_b,
                    math.pi / 4.0 * (d_b * d_b - d_drill * d_drill) * l_b,
                    z_lo,
                    z_hi,
                    inner_d=d_drill,
                )
            )
        else:
            inner.append(
                _InnerPass(
                    setup_no,
                    OP_DRILLING,
                    d_b,
                    f"Установ {setup_no}: Осевое сверление Ø{d_b:.1f} × {l_b:.1f} мм",
                    l_b,
                    math.pi / 4.0 * d_b * d_b * l_b,
                    z_lo,
                    z_hi,
                )
            )
    for g in enl_groups:
        setup_no = _setup_of_side(1 if g.through_like or g.side == 1 else 2)
        if (
            g.from_outer
            and g.d >= _FACE_GROOVE_MIN_D_MM
            and g.length >= _FACE_GROOVE_MIN_DEPTH_MM
        ):
            # Глубокая кольцевая полость от наружной границы (ступица ↔
            # обод): расточной резец не врезается в сплошной диск —
            # сначала торцевая канавочная выборка (трепанация)
            code = OP_FACE_GROOVING
            kind = "Торцевая канавочная выборка (трепанация)"
        elif g.d > _BORE_DRILL_MAX_D_MM:
            code = OP_BORING
            kind = "Кольцевая выточка" if g.from_outer else "Растачивание"
        else:
            code = OP_DRILLING
            kind = "Цековка"
        inner.append(
            _InnerPass(
                setup_no,
                code,
                g.d,
                f"Установ {setup_no}: {kind} Ø{g.d_in:.1f} → Ø{g.d:.1f} мм",
                g.length,
                g.volume,
                g.z_lo,
                g.z_hi,
                inner_d=g.d_in,
            )
        )

    # Консолидация одноимённых Ø внутри установа (GROUP BY setup, op, Ø):
    # предсверление под расточку может совпасть с осевым сверлением того же
    # Ø — «зебра» одинаковых строк запрещена правилом 3
    consolidated: list[_InnerPass] = []
    index_by_key: dict[tuple[int, str, int], int] = {}
    for p in inner:
        key = (p.setup_number, p.operation_code, round(p.sort_d))
        if key in index_by_key:
            base = consolidated[index_by_key[key]]
            consolidated[index_by_key[key]] = _InnerPass(
                base.setup_number,
                base.operation_code,
                base.sort_d,
                base.title,
                base.length + p.length,
                base.volume + p.volume,
                min(base.z_lo, p.z_lo),
                max(base.z_hi, p.z_hi),
                inner_d=base.inner_d,
            )
        else:
            index_by_key[key] = len(consolidated)
            consolidated.append(p)
    inner = consolidated

    # Боковая площадь внутренних поверхностей + торцевые кольца детали —
    # догрузка базиса чистового объёма (расточки/выточки тоже чистятся)
    inner_lateral = {1: 0.0, 2: 0.0}
    for p in inner:
        inner_lateral[p.setup_number] += math.pi * p.sort_d * p.length
    end_face_area = {1: 0.0, 2: 0.0}
    if outer_ivs:
        first, last = outer_ivs[0], outer_ivs[-1]
        d_bore_top = last.bore_d or through_d
        d_bore_bottom = first.bore_d or through_d
        end_face_area[_setup_of_side(1)] += (
            math.pi / 4.0 * (last.outer_d**2 - d_bore_top**2)
        )
        end_face_area[_setup_of_side(2)] += (
            math.pi / 4.0 * (first.outer_d**2 - d_bore_bottom**2)
        )

    # Подрезка торцов: верхний торец (+Z, Установ 1) — полный круг,
    # нижний — кольцо за вычетом сквозного отверстия
    facing_rows: list[tuple[int, float, float, float, float]] = []
    if facing_allowance > 0.05:
        facing_rows.append((1, stock_d, 0.0, max_z, blank_z_max))
        facing_rows.append((_setup_of_side(2), stock_d, through_d, blank_z_min, min_z))

    # --- Сборка: установы по возрастанию, внутри установа — подрезка
    # торца -> черновое (по убыванию Ø) -> внутренние (по возрастанию Ø)
    # -> чистовое
    features: list[RecognizedFeature] = []
    turning = None
    if round_stock is not None and stock_z_start is not None:
        sawing, turning = round_stock_requirements(round_stock)
        if round_stock.saw_kerf_mm > 0:
            features.append(
                RecognizedFeature(
                    step_order=0,
                    setup_number=0,
                    setup_title="Подготовка заготовки",
                    operation_code=OP_SAWING,
                    title="Отрезка заготовки",
                    z_start_mm=stock_z_start,
                    z_end_mm=blank_z_min,
                    diameter_mm=stock_d,
                    length_mm=round_stock.saw_kerf_mm,
                    volume_mm3=round_stock.volume_mm3(round_stock.saw_kerf_mm),
                    cut_zones=(
                        RadialCut(
                            *stock_center_xy, stock_z_start, blank_z_min, 0, stock_d / 2
                        ),
                    ),
                    show_cut_zone=True,
                    requirements=sawing,
                )
            )
    for s in (1, 2) if needs_reposition else (1,):
        for _, f_d, f_d_in, fz_lo, fz_hi in (r for r in facing_rows if r[0] == s):
            f_len = fz_hi - fz_lo
            features.append(
                RecognizedFeature(
                    step_order=0,
                    setup_number=s,
                    operation_code=OP_FACING,
                    title=f"Установ {s}: Подрезка торца (припуск {f_len:.1f} мм)",
                    z_start_mm=round(fz_lo, 1),
                    z_end_mm=round(fz_hi, 1),
                    diameter_mm=round(f_d, 1),
                    length_mm=round(f_len, 1),
                    volume_mm3=round(math.pi / 4.0 * (f_d**2 - f_d_in**2) * f_len, 1),
                    inner_diameter_mm=round(f_d_in, 1),
                    d_from_mm=round(f_d_in, 1),
                    d_to_mm=round(f_d, 1),
                    requirements=turning,
                    cut_zones=(
                        (
                            RadialCut(
                                *stock_center_xy, fz_lo, fz_hi, f_d_in / 2, f_d / 2
                            ),
                        )
                        if round_stock is not None
                        else ()
                    ),
                )
            )
        for _, d_pass, d_from, vol, z_lo, z_hi, length, row_segments in (
            row for row in rough_rows if row[0] == s
        ):
            title = (
                f"Установ {s}: Черновое точение Ø{d_from:.1f} → Ø{d_pass:.1f} мм "
                f"(L={length:.1f} мм)"
            )
            features.append(
                RecognizedFeature(
                    step_order=0,
                    setup_number=s,
                    operation_code=OP_TURNING_ROUGH,
                    title=title,
                    z_start_mm=round(z_lo, 1),
                    z_end_mm=round(z_hi, 1),
                    diameter_mm=round(d_pass, 1),
                    length_mm=round(length, 1),
                    volume_mm3=round(vol * 0.8, 1),
                    d_from_mm=round(d_from, 1),
                    d_to_mm=round(d_pass, 1),
                    zone_segments=tuple(
                        (round(seg[0], 1), round(seg[1], 1)) for seg in row_segments
                    ),
                    requirements=turning,
                    cut_zones=(
                        tuple(
                            RadialCut(*stock_center_xy, lo, hi, d_pass / 2, d_from / 2)
                            for lo, hi in row_segments
                        )
                        if round_stock is not None
                        else ()
                    ),
                )
            )
        # Канавки/проточки: отдельные переходы канавочным резцом — независимо
        # от порога объёма черновых (мелкие 2×0,3 под выход круга раньше
        # растворялись в консолидации проходов и не попадали в маршрут)
        for i in sorted(g for g in groove_idx if setup_of[g] == s):
            iv = outer_ivs[i]
            neighbours = [
                outer_ivs[j].outer_d for j in (i - 1, i + 1) if 0 <= j < len(outer_ivs)
            ]
            d_neighbour = max(neighbours, default=iv.outer_d)
            features.append(
                RecognizedFeature(
                    step_order=0,
                    setup_number=s,
                    operation_code=OP_GROOVING,
                    title=(
                        f"Установ {s}: Канавка Ø{iv.outer_d:.1f} × {iv.length:.1f} мм "
                        f"(шейка Ø{d_neighbour:.1f})"
                    ),
                    z_start_mm=round(iv.z_start, 1),
                    z_end_mm=round(iv.z_end, 1),
                    diameter_mm=round(iv.outer_d, 1),
                    length_mm=round(iv.length, 1),
                    volume_mm3=round(
                        math.pi / 4.0 * (d_neighbour**2 - iv.outer_d**2) * iv.length,
                        1,
                    ),
                    d_from_mm=round(d_neighbour, 1),
                    d_to_mm=round(iv.outer_d, 1),
                )
            )
        for p in sorted(
            (p for p in inner if p.setup_number == s),
            key=lambda p: (_OP_PRIORITY[p.operation_code], p.sort_d),
        ):
            features.append(
                RecognizedFeature(
                    step_order=0,
                    setup_number=s,
                    operation_code=p.operation_code,
                    title=p.title,
                    z_start_mm=round(p.z_lo, 1),
                    z_end_mm=round(p.z_hi, 1),
                    diameter_mm=round(p.sort_d, 1),
                    length_mm=round(p.length, 1),
                    volume_mm3=round(p.volume, 1),
                    inner_diameter_mm=round(p.inner_d, 1),
                    d_from_mm=round(p.inner_d, 1),
                    d_to_mm=round(p.sort_d, 1),
                )
            )
        # Чистовое точение по интервалам — посадочная шейка чистится СВОИМ
        # чертёжным Ø (строка на интервал сетки): консолидированная группа
        # показывала средний Ø группы на все шейки сразу. Объём —
        # поверхностная модель (припуск × площадь образующей реального Ø),
        # торцевые доводки относятся к концевым интервалам детали.
        finish_intervals = [
            i for i in range(len(outer_ivs)) if setup_of[i] == s and i not in groove_idx
        ]
        if finish_intervals:
            end_face_extra: dict[int, float] = {}
            if outer_ivs:
                for end_i, area in (
                    (len(outer_ivs) - 1, end_face_area.get(_setup_of_side(1), 0.0)),
                    (0, end_face_area.get(_setup_of_side(2), 0.0)),
                ):
                    if setup_of[end_i] == s and end_i not in groove_idx:
                        end_face_extra[end_i] = end_face_extra.get(end_i, 0.0) + area
            # Слипание СМЕЖНЫХ интервалов одного Ø (тесселяционный шум
            # фасок/рёбер дробит шейку): реальная шейка — один переход;
            # одноимённые НЕсмежные шейки остаются отдельными строками
            necks: list[list[int]] = []
            for i in finish_intervals:
                if necks and (
                    abs(outer_ivs[i].outer_d - outer_ivs[necks[-1][0]].outer_d)
                    <= _FINISH_MERGE_D_MM
                ):
                    necks[-1].append(i)
                else:
                    necks.append([i])
            for neck in necks:
                d_neck = max(outer_ivs[i].outer_d for i in neck)
                z_lo_n = min(outer_ivs[i].z_start for i in neck)
                z_hi_n = max(outer_ivs[i].z_end for i in neck)
                l_neck = sum(outer_ivs[i].length for i in neck)
                lat = math.pi * d_neck * l_neck
                vol = _FINISH_ALLOWANCE_MM * (
                    lat + sum(end_face_extra.get(i, 0.0) for i in neck)
                )
                features.append(
                    RecognizedFeature(
                        step_order=0,
                        setup_number=s,
                        operation_code=OP_TURNING_FINISH,
                        title=(
                            f"Установ {s}: Чистовое точение Ø{d_neck:.1f} "
                            f"(L={l_neck:.1f} мм, припуск "
                            f"{_FINISH_ALLOWANCE_MM:.1f} мм по поверхности)"
                        ),
                        z_start_mm=round(z_lo_n, 1),
                        z_end_mm=round(z_hi_n, 1),
                        diameter_mm=round(d_neck, 1),
                        length_mm=round(z_hi_n - z_lo_n, 1),
                        volume_mm3=round(vol, 1),
                        requirements=turning,
                    )
                )
        # Чистовая доводка внутренних поверхностей установа (установы
        # без наружных ступеней — например, только расточка — тоже чистятся)
        inner_lat_s = inner_lateral.get(s, 0.0)
        if inner_lat_s > 0.0:
            members_inner = [p for p in inner if p.setup_number == s]
            d_inner = max(p.sort_d for p in members_inner)
            z_lo_i = min(p.z_lo for p in members_inner)
            z_hi_i = max(p.z_hi for p in members_inner)
            features.append(
                RecognizedFeature(
                    step_order=0,
                    setup_number=s,
                    operation_code=OP_TURNING_FINISH,
                    title=(
                        f"Установ {s}: Чистовая доводка внутренних поверхностей "
                        f"(до Ø{d_inner:.1f}, припуск {_FINISH_ALLOWANCE_MM:.1f} мм)"
                    ),
                    z_start_mm=round(z_lo_i, 1),
                    z_end_mm=round(z_hi_i, 1),
                    diameter_mm=round(d_inner, 1),
                    length_mm=round(z_hi_i - z_lo_i, 1),
                    volume_mm3=round(_FINISH_ALLOWANCE_MM * inner_lat_s, 1),
                    inner_diameter_mm=round(d_inner, 1),
                )
            )

    # Внеосевые элементы (пазы/лыски/окна) — после токарных установов.
    # Большой съём — пара переходов: черновая выборка фрезой Ø20 (~85%)
    # + чистовой обход контуров Ø10 (~15%) — концевой Ø10 не выбирает
    # сотни см³ (аудит, Часть II.4)
    if non_axial_area > _MIN_MILL_AREA_MM2:
        z0, z1 = non_axial_z_bounds
        mill_setup = 3 if needs_reposition else 2
        mill_vol = non_axial_area * 2.5
        mill_rows: list[tuple[float, float, str]] = []
        if mill_vol > _MILL_SPLIT_VOLUME_MM3:
            mill_rows.append(
                (
                    _MILL_ROUGH_TOOL_D_MM,
                    mill_vol * 0.85,
                    (
                        f"Фрезерный установ {mill_setup}: Черновая выборка окон "
                        f"фрезой Ø{_MILL_ROUGH_TOOL_D_MM:.0f} "
                        f"(зона Z={z0:.1f}..{z1:.1f} мм)"
                    ),
                )
            )
            mill_rows.append(
                (
                    _MILL_FINISH_TOOL_D_MM,
                    mill_vol * 0.15,
                    f"Фрезерный установ {mill_setup}: Чистовой обход контуров "
                    f"фрезой Ø{_MILL_FINISH_TOOL_D_MM:.0f}",
                )
            )
        else:
            mill_rows.append(
                (
                    _MILL_FINISH_TOOL_D_MM,
                    mill_vol,
                    f"Фрезерный установ: пазы/лыски (зона Z={z0:.1f}..{z1:.1f} мм)",
                )
            )
        for m_d, m_vol, m_title in mill_rows:
            features.append(
                RecognizedFeature(
                    step_order=0,
                    setup_number=mill_setup,
                    operation_code=OP_MILLING,
                    title=m_title,
                    z_start_mm=z0,
                    z_end_mm=z1,
                    diameter_mm=m_d,
                    length_mm=max(z1 - z0, 5.0),
                    volume_mm3=round(m_vol, 1),
                )
            )

    def _secondary(f: RecognizedFeature) -> float:
        if f.operation_code == OP_TURNING_ROUGH:
            return -f.diameter_mm
        if f.operation_code in (OP_DRILLING, OP_BORING):
            return f.diameter_mm
        return 0.0

    features.sort(
        key=lambda f: (
            f.setup_number,
            _OP_PRIORITY.get(f.operation_code, 9),
            _secondary(f),
        )
    )
    features = [replace(f, step_order=10 + 5 * i) for i, f in enumerate(features)]
    aux_codes = ["cutting", "cnc_setup", "deburring"]
    if needs_reposition:
        aux_codes.append("reposition")
    return ProcessPlanResult(
        part_family=PART_FAMILY_ROD,
        needs_reposition=needs_reposition,
        recommended_aux_codes=tuple(aux_codes),
        features=tuple(features),
        stock_diameter_mm=stock_d if round_stock is not None else round(stock_d, 1),
        stock_length_mm=stock_l if round_stock is not None else round(stock_l, 1),
        blank_volume_mm3=v_blank,
        net_volume_mm3=v_net_mm3,
        removed_volume_mm3=max(0.0, v_blank - v_net_mm3),
        chamfer_count=chamfer_count,
        groove_count=groove_count,
        stock_center_xy=stock_center_xy,
        stock_z_start_mm=stock_z_start,
    )


def _build_plate_route(
    *,
    min_z: float,
    max_z: float,
    extents: tuple[float, float, float],
    top_area: float,
    inner_side_area: float,
    bottom_chamfer_area: float,
    non_axial_area: float,
    v_net_mm3: float,
) -> ProcessPlanResult:
    """Маршрут плитной/корпусной детали (§6.1 ТЗ): торцевание -> черновая ->
    сверление/окна -> чистовая -> [переворот: низ + фаски] -> зачистка.

    Объёмы переходов — оценки от фактического съёма (v_blank - v_net):
    точные по-переходные дифференцировки даёт MODEL-конвейер по фичам.
    """
    length, width, height = extents
    stock_l = round(length + _PLATE_ALLOWANCE_XY_MM, 1)
    stock_w = round(width + _PLATE_ALLOWANCE_XY_MM, 1)
    stock_h = round(height + _PLATE_ALLOWANCE_Z_MM, 1)
    v_blank = stock_l * stock_w * stock_h
    v_removed = max(0.0, v_blank - v_net_mm3)

    # Нижние фаски/наклонные грани недоступны сверху -> переворот
    needs_reposition = bottom_chamfer_area > _MIN_MILL_AREA_MM2

    face_vol = min(v_removed, top_area * _TOP_FACING_MM)
    drill_vol = min(
        max(0.0, v_removed - face_vol), inner_side_area * _PLATE_HOLE_EQ_D_MM / 4.0
    )
    bottom_vol = min(
        max(0.0, v_removed - face_vol - drill_vol),
        bottom_chamfer_area * _BOTTOM_FINISH_MM,
    )
    mill_total = max(0.0, v_removed - face_vol - drill_vol - bottom_vol)
    rough_vol = mill_total * 0.8
    finish_vol = mill_total * 0.2

    features: list[RecognizedFeature] = [
        RecognizedFeature(
            step_order=20,
            setup_number=1,
            operation_code=OP_MILLING,
            title=(
                "Установ 1: Фрезерование верхней базовой плоскости "
                f"(съём {_TOP_FACING_MM:.0f} мм)"
            ),
            z_start_mm=max_z,
            z_end_mm=max_z + _TOP_FACING_MM,
            diameter_mm=0.0,
            length_mm=_TOP_FACING_MM,
            volume_mm3=round(face_vol, 1),
        ),
        RecognizedFeature(
            step_order=30,
            setup_number=1,
            operation_code=OP_MILLING,
            title="Установ 1: Черновое фрезерование контура и карманов (80% съёма)",
            z_start_mm=min_z,
            z_end_mm=max_z,
            diameter_mm=0.0,
            length_mm=height,
            volume_mm3=round(rough_vol, 1),
        ),
    ]
    if drill_vol > 0.0:
        features.append(
            RecognizedFeature(
                step_order=40,
                setup_number=1,
                operation_code=OP_DRILLING,
                title=(
                    "Установ 1: Сверление сквозных отверстий и окон "
                    f"(боковая площадь {inner_side_area / 100.0:.1f} см²)"
                ),
                z_start_mm=min_z,
                z_end_mm=max_z,
                diameter_mm=_PLATE_HOLE_EQ_D_MM,
                length_mm=height,
                volume_mm3=round(drill_vol, 1),
            )
        )
    if finish_vol > 0.0 or non_axial_area > _MIN_MILL_AREA_MM2:
        features.append(
            RecognizedFeature(
                step_order=50,
                setup_number=1,
                operation_code=OP_MILLING,
                title="Установ 1: Чистовой обход контура и стенок в размер",
                z_start_mm=min_z,
                z_end_mm=max_z,
                diameter_mm=0.0,
                length_mm=height,
                volume_mm3=round(finish_vol, 1),
            )
        )
    if needs_reposition:
        features.extend(
            [
                RecognizedFeature(
                    step_order=60,
                    setup_number=2,
                    operation_code=OP_MILLING,
                    title="Переворот: обработка нижней плоскости и фасок",
                    z_start_mm=min_z - _TOP_FACING_MM,
                    z_end_mm=min_z + _BOTTOM_FINISH_MM,
                    diameter_mm=0.0,
                    length_mm=_TOP_FACING_MM + _BOTTOM_FINISH_MM,
                    volume_mm3=round(bottom_vol, 1),
                ),
            ]
        )

    aux_codes = ["cutting", "cnc_setup", "deburring"]
    if needs_reposition:
        aux_codes.append("reposition")
    return ProcessPlanResult(
        part_family=PART_FAMILY_PLATE,
        needs_reposition=needs_reposition,
        recommended_aux_codes=tuple(aux_codes),
        features=tuple(features),
        stock_box_mm=(stock_l, stock_w, stock_h),
        blank_volume_mm3=v_blank,
        net_volume_mm3=v_net_mm3,
        removed_volume_mm3=v_removed,
    )


def analyze_stl_and_build_route(
    stl_bytes: bytes,
    *,
    v_net_mm3: float,
    axial_cv: float | None = None,
    morphology: str | None = None,
    z_step_bin_mm: float = 1.0,
) -> ProcessPlanResult:
    """Обёртка: STL-байты -> треугольники -> маршрут."""
    triangles = parse_stl_triangles(stl_bytes)
    if not triangles:
        raise ValueError("STL не содержит треугольников")
    return analyze_triangles_and_build_route(
        triangles,
        v_net_mm3=v_net_mm3,
        axial_cv=axial_cv,
        morphology=morphology,
        z_step_bin_mm=z_step_bin_mm,
    )
