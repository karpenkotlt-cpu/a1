import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    HoleArrayFeature,
    RectPocketFeature,
    T1Template,
    T2Template,
    T3Template,
    T4Template,
    T5Template,
)
from app.domain.machining_norms import MACHINING_NORMS_V1

# Этап 1 (ТЭО/Go-No-Go): реальный сортамент проката вместо «впритык».
# Стандартный ряд горячекатаного/калиброванного круга, мм.
GOST_ROUND_DIAMETERS_MM: tuple[float, ...] = (
    10,
    12,
    14,
    16,
    18,
    20,
    22,
    25,
    28,
    30,
    32,
    36,
    40,
    45,
    50,
    56,
    60,
    65,
    70,
    75,
    80,
    85,
    90,
    95,
    100,
    110,
    120,
    130,
    140,
    150,
    160,
    180,
    200,
    220,
    250,
)

# ГОСТ 2590-2006, таблица 1. Сокращённый ряд выше нужен для воспроизведения
# запросов со старым контрактом и нормативами ступенчатого вала.
HOT_ROLLED_ROUND_DIAMETERS_MM: tuple[float, ...] = (
    5,
    5.5,
    6,
    6.3,
    6.5,
    7,
    8,
    9,
    *range(10, 49),
    50,
    52,
    53,
    54,
    55,
    56,
    58,
    60,
    62,
    63,
    65,
    67,
    68,
    70,
    72,
    73,
    75,
    78,
    80,
    82,
    85,
    87,
    90,
    92,
    95,
    97,
    100,
    105,
    110,
    115,
    120,
    125,
    130,
    135,
    140,
    145,
    150,
    155,
    160,
    165,
    170,
    175,
    180,
    185,
    190,
    195,
    200,
    210,
    220,
    230,
    240,
    250,
    260,
    270,
)
# Ширина реза ленточной пилы на деталь и припуск на подрезку торцов
SAW_KERF_MM = MACHINING_NORMS_V1.round_saw_kerf_mm
END_FACING_MM = MACHINING_NORMS_V1.round_end_facing_mm

ROUND_DIGITS = 3


@dataclass(frozen=True)
class RoundStock:
    diameter_mm: float
    part_length_mm: float
    saw_kerf_mm: float = SAW_KERF_MM
    facing_allowance_mm: float = END_FACING_MM
    assortment_id: int | None = None
    standard: str | None = None

    @property
    def variant_id(self) -> str:
        if self.assortment_id is not None:
            return f"assortment:{self.assortment_id}"
        return f"round:{self.diameter_mm!r}:{self.purchase_length_mm!r}"

    @property
    def purchase_length_mm(self) -> float:
        return self.part_length_mm + self.saw_kerf_mm + self.facing_allowance_mm

    @property
    def after_saw_length_mm(self) -> float:
        return self.part_length_mm + self.facing_allowance_mm

    def volume_mm3(self, length_mm: float) -> float:
        return math.pi / 4.0 * self.diameter_mm**2 * length_mm


@dataclass(frozen=True)
class GeometryMetrics:
    v_net_mm3: float
    v_gross_mm3: float
    a_surf_mm2: float
    a_outer_mm2: float = 0.0
    a_inner_mm2: float = 0.0
    # Заготовка из стандартного проката (тела вращения): диаметр ряда
    # ГОСТ и длина с резом пилы/торцовкой; None — плита/поковка/доработка
    stock_diameter_mm: float | None = None
    blank_length_mm: float | None = None
    v_blank_mm3: float = 0.0
    round_stock: RoundStock | None = None


def blank_machining_allowance_mm(max_diameter_mm: float) -> float:
    """Припуск на обдирку диаметра: 2–4 мм в зависимости от габарита."""
    small, medium = MACHINING_NORMS_V1.round_allowance_limits_mm
    index = int(max_diameter_mm >= small) + int(max_diameter_mm >= medium)
    return MACHINING_NORMS_V1.round_diameter_allowances_mm[index]


def standard_stock_diameter_mm(
    required_diameter_mm: float,
    diameters: Sequence[float] = GOST_ROUND_DIAMETERS_MM,
) -> float:
    """Ближайший диаметр заданного ряда, за его пределами — целый вверх."""
    for diameter in diameters:
        if diameter >= required_diameter_mm:
            return diameter
    return float(math.ceil(required_diameter_mm))


# Поперечная пара габаритов осевой детали различается < 5% от наибольшей
AXIS_REL_EPS = MACHINING_NORMS_V1.round_axis_relative_tolerance


def rotation_axis_by_extents(extents_mm: Sequence[float]) -> Literal["x", "y", "z"]:
    """Ось вращения детали по поперечной паре габаритов (bbox-эвристика).

    Зеркало дискриминации инцидента «червяк вдоль X»: X≈Y — ось Z (вал
    вдоль Z либо колесо), Y≈Z — ось X, X≈Z — ось Y. Неопределимый случай
    (все габариты различны) — Z: исторический контракт планов/заготовки,
    пусть решает бюджет времени стража баланса.
    """
    ex, ey, ez = (float(v) for v in extents_mm)
    spread = max(ex, ey, ez)
    if spread <= 0.0:
        return "z"
    eps = spread * AXIS_REL_EPS
    if abs(ex - ey) <= eps:
        return "z"
    if abs(ey - ez) <= eps:
        return "x"
    if abs(ex - ez) <= eps:
        return "y"
    return "z"


def round_mesh_dimensions(
    extents_mm: tuple[float, float, float],
    enclosing_diameters_mm: tuple[float, float, float] | None = None,
    preferred_axis: Literal["x", "y", "z"] | None = None,
) -> tuple[float, float]:
    axis = {"x": 0, "y": 1, "z": 2}[
        preferred_axis or rotation_axis_by_extents(extents_mm)
    ]
    diameter = (
        enclosing_diameters_mm[axis]
        if enclosing_diameters_mm is not None
        else max(value for index, value in enumerate(extents_mm) if index != axis)
    )
    return diameter, extents_mm[axis]


def stock_box_dimensions(
    extents_mm: tuple[float, float, float], allowance_mm: float
) -> tuple[float, float, float]:
    x, y, z = extents_mm
    pad = 2.0 * allowance_mm
    return x + pad, y + pad, z + pad


def select_round_stock(max_diameter_mm: float, part_length_mm: float) -> RoundStock:
    required = max_diameter_mm + blank_machining_allowance_mm(max_diameter_mm)
    return RoundStock(standard_stock_diameter_mm(required), part_length_mm)


def rotation_blank_mm3(
    max_diameter_mm: float, part_length_mm: float
) -> tuple[float, float, float]:
    """Заготовка «круг ГОСТ × длина с резом пилы и торцовкой».

    Возвращает (диаметр проката, длина заготовки, объём заготовки):
    Dгост ≥ Dmax + припуск на обдирку; L = Lдетали + рез пилы + торцовка.
    """
    stock = select_round_stock(max_diameter_mm, part_length_mm)
    length = stock.purchase_length_mm
    return stock.diameter_mm, length, stock.volume_mm3(length)


def _rotation_volume_mm3(steps: list[tuple[float, float]]) -> float:
    return sum(math.pi / 4.0 * (d * d) * length for d, length in steps)


def _hole_volume_mm3(feature: HoleArrayFeature) -> float:
    volume = feature.count * math.pi / 4.0 * feature.diameter**2 * feature.depth
    if feature.counterbore_diameter and feature.counterbore_depth:
        volume += (
            feature.count
            * math.pi
            / 4.0
            * (feature.counterbore_diameter**2 - feature.diameter**2)
            * feature.counterbore_depth
        )
    return volume


def _pocket_volume_mm3(feature: RectPocketFeature) -> float:
    return feature.count * feature.length * feature.width * feature.depth


def _features_volume_mm3(request: CalculateRequestDTO) -> float:
    total = 0.0
    for feature in request.features:
        if isinstance(feature, HoleArrayFeature):
            total += _hole_volume_mm3(feature)
        elif isinstance(feature, RectPocketFeature):
            total += _pocket_volume_mm3(feature)
    return total


def _t1_metrics(template: T1Template, features_volume: float) -> GeometryMetrics:
    steps = [(s.diameter, s.length) for s in template.dimensions.steps]
    v_base = _rotation_volume_mm3(steps)
    d_max = max(d for d, _ in steps)
    total_l = sum(length for _, length in steps)
    stock = select_round_stock(d_max, total_l)
    blank_l = stock.purchase_length_mm
    v_gross = stock.volume_mm3(blank_l)
    a_side = sum(math.pi * d * length for d, length in steps)
    a_faces = math.pi / 4.0 * (steps[0][0] ** 2 + steps[-1][0] ** 2)
    a_outer = a_side + a_faces
    return GeometryMetrics(
        v_net_mm3=v_base - features_volume,
        v_gross_mm3=v_gross,
        a_surf_mm2=a_outer,
        a_outer_mm2=a_outer,
        stock_diameter_mm=stock.diameter_mm,
        blank_length_mm=blank_l,
        v_blank_mm3=v_gross,
        round_stock=stock,
    )


def _t2_metrics(template: T2Template, features_volume: float) -> GeometryMetrics:
    outer = [(s.diameter, s.length) for s in template.dimensions.outer_steps]
    inner = [(s.diameter, s.length) for s in template.dimensions.inner_steps]
    v_base = _rotation_volume_mm3(outer) - _rotation_volume_mm3(inner)
    d_max = max(d for d, _ in outer)
    total_l = sum(length for _, length in outer)
    stock_d, blank_l, v_gross = rotation_blank_mm3(d_max, total_l)
    a_side_outer = sum(math.pi * d * length for d, length in outer)
    a_side_inner = sum(math.pi * d * length for d, length in inner)
    a_faces = math.pi / 4.0 * (outer[0][0] ** 2 + outer[-1][0] ** 2)
    a_outer = a_side_outer + a_faces
    return GeometryMetrics(
        v_net_mm3=v_base - features_volume,
        v_gross_mm3=v_gross,
        a_surf_mm2=a_outer + a_side_inner,
        a_outer_mm2=a_outer,
        a_inner_mm2=a_side_inner,
        stock_diameter_mm=stock_d,
        blank_length_mm=blank_l,
        v_blank_mm3=v_gross,
    )


def _t3_metrics(template: T3Template, features_volume: float) -> GeometryMetrics:
    d = template.dimensions.outer_diameter
    t = template.dimensions.thickness
    d_center = template.dimensions.center_hole_diameter
    v_base = math.pi / 4.0 * (d * d - d_center * d_center) * t
    stock_d, blank_l, v_gross = rotation_blank_mm3(d, t)
    a_outer = math.pi * d * t + 2.0 * math.pi / 4.0 * (d * d - d_center * d_center)
    a_inner = math.pi * d_center * t
    return GeometryMetrics(
        v_net_mm3=v_base - features_volume,
        v_gross_mm3=v_gross,
        a_surf_mm2=a_outer + a_inner,
        a_outer_mm2=a_outer,
        a_inner_mm2=a_inner,
        stock_diameter_mm=stock_d,
        blank_length_mm=blank_l,
        v_blank_mm3=v_gross,
    )


def _t4_metrics(template: T4Template, features_volume: float) -> GeometryMetrics:
    length = template.dimensions.length
    width = template.dimensions.width
    height = template.dimensions.height
    v_base = length * width * height
    a = _template_allowance_mm()
    v_gross = (length + 2 * a) * (width + 2 * a) * (height + 2 * a)
    a_surf = 2.0 * (length * width + length * height + width * height)
    return GeometryMetrics(
        v_net_mm3=v_base - features_volume,
        v_gross_mm3=v_gross,
        a_surf_mm2=a_surf,
        a_outer_mm2=a_surf,
        v_blank_mm3=v_gross,
    )


def _t5_metrics(template: T5Template, features_volume: float) -> GeometryMetrics:
    length = template.dimensions.length
    width = template.dimensions.width
    height = template.dimensions.height
    v_base = length * width * height * (1.0 - template.dimensions.removal_ratio)
    a = _template_allowance_mm()
    v_gross = (length + 2 * a) * (width + 2 * a) * (height + 2 * a)
    a_surf = 2.0 * (length * width + length * height + width * height)
    return GeometryMetrics(
        v_net_mm3=v_base - features_volume,
        v_gross_mm3=v_gross,
        a_surf_mm2=a_surf,
        a_outer_mm2=a_surf,
        v_blank_mm3=v_gross,
    )


def net_metrics(request: CalculateRequestDTO) -> GeometryMetrics:
    """CSG: Vnet = Vbase − Σ Vfeatures; Vgross = заготовка с припусками."""
    template = request.base_template
    if template is None:
        raise ValueError(
            "net_metrics требует base_template (TEMPLATE-режим); "
            "MODEL-режим считается через Delta-конвейер"
        )
    features_volume = _features_volume_mm3(request)
    if isinstance(template, T1Template):
        metrics = _t1_metrics(template, features_volume)
    elif isinstance(template, T2Template):
        _validate_bushing(template)
        metrics = _t2_metrics(template, features_volume)
    elif isinstance(template, T3Template):
        if (
            template.dimensions.center_hole_diameter
            >= template.dimensions.outer_diameter
        ):
            raise ValueError(
                "Диаметр центрального отверстия T3 должен быть меньше "
                "наружного диаметра."
            )
        metrics = _t3_metrics(template, features_volume)
    else:
        dimensions = template.dimensions
        for feature in request.features:
            if isinstance(feature, RectPocketFeature):
                footprint = sorted((feature.length, feature.width))
                blank = sorted((dimensions.length, dimensions.width))
                if (
                    footprint[0] > blank[0]
                    or footprint[1] > blank[1]
                    or feature.depth > dimensions.height
                ):
                    raise ValueError(
                        "Длина, ширина и глубина кармана должны укладываться "
                        "в габариты детали."
                    )
            elif isinstance(feature, HoleArrayFeature) and (
                max(feature.diameter, feature.counterbore_diameter or 0.0)
                > min(dimensions.length, dimensions.width)
                or not feature.is_through
                and feature.depth > dimensions.height
            ):
                raise ValueError(
                    "Диаметр и глубина отверстия выходят за габариты детали."
                )
        metrics = (
            _t5_metrics(template, features_volume)
            if isinstance(template, T5Template)
            else _t4_metrics(template, features_volume)
        )
    for feature in request.features:
        if isinstance(feature, HoleArrayFeature) and (
            (feature.counterbore_diameter is None)
            != (feature.counterbore_depth is None)
            or feature.counterbore_diameter is not None
            and (
                feature.counterbore_diameter <= feature.diameter
                or (feature.counterbore_depth or 0.0) > feature.depth
            )
        ):
            raise ValueError(
                "Для цековки задайте диаметр больше диаметра отверстия "
                "и глубину в пределах отверстия."
            )
    validate_physical_geometry(
        metrics.v_net_mm3, metrics.v_gross_mm3, metrics.a_surf_mm2
    )
    return metrics


def _validate_bushing(template: T2Template) -> None:
    total_length = sum(step.length for step in template.dimensions.outer_steps)
    if (
        sum(step.length for step in template.dimensions.inner_steps)
        > total_length + 1e-8
    ):
        raise ValueError("Длина расточки T2 превышает длину детали.")
    outer = iter(template.dimensions.outer_steps)
    outer_step = next(outer)
    outer_end = outer_step.length
    inner_start = 0.0
    for inner_step in template.dimensions.inner_steps:
        inner_end = inner_start + inner_step.length
        while inner_start < inner_end - 1e-8:
            if inner_start >= outer_end:
                outer_step = next(outer)
                outer_end += outer_step.length
            if inner_step.diameter >= outer_step.diameter:
                raise ValueError(
                    "Внутренний диаметр ступени T2 должен быть меньше "
                    "наружного на её длине."
                )
            inner_start = min(inner_end, outer_end)
        inner_start = inner_end


def validate_physical_geometry(
    net_mm3: float, gross_mm3: float, area_mm2: float
) -> None:
    if not all(
        math.isfinite(value) and value > 0.0 for value in (net_mm3, gross_mm3, area_mm2)
    ):
        raise ValueError(
            "Объём детали, объём заготовки и площадь детали должны быть "
            "положительными и конечными."
        )
    if net_mm3 > gross_mm3 and not math.isclose(
        net_mm3, gross_mm3, rel_tol=1e-9, abs_tol=1e-6
    ):
        raise ValueError("Объём готовой детали больше объёма исходной заготовки.")


def drilling_depth_mm(feature: HoleArrayFeature) -> float:
    return feature.depth + MACHINING_NORMS_V1.drill_approach_mm


def _template_allowance_mm() -> float:
    norms = MACHINING_NORMS_V1
    return (
        norms.template_radial_allowance_mm
        + norms.template_face_allowance_mm
        - norms.template_cut_width_mm
    )
