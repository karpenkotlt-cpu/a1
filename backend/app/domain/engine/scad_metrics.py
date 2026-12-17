"""SCAD-режим расчёта: подмена геометрии метриками STL-сетки.

Домен остаётся чистым: сетку меряет инфраструктура (app/services/scad_compiler)
и передаёт сюда неизменяемый MeshMeasurements. Правила слияния с аналитикой:

- v_net и полная площадь — из сетки (реальная геометрия пользователя);
- v_gross — аналитическая заготовка с припусками (geometry.py), золотые
  числа TEMPLATE-режима не зависят от способа компиляции;
- a_inner — боковая поверхность отверстий (HOLE_ARRAY) и центральной
  расточки (T2 inner_steps / T3 center hole): именно она тарифицируется
  INNER_OPERATION, а «конверт заготовки» технологически внутренней
  поверхностью не является.
"""

import math
from dataclasses import dataclass, replace
from typing import Literal

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    HoleArrayFeature,
    T2Template,
    T3Template,
)
from app.domain.engine import geometry
from app.domain.engine.geometry import GeometryMetrics


@dataclass(frozen=True)
class MeshMeasurements:
    """Метрики прекомпилированной STL-сетки (мм, мм², мм³).

    principal_inertia — главные моменты инерции (fallback-морфология);
    radial_section_cv — CV радиуса внешнего контура сечения ⟂ оси симметрии
    (точный критерий «тело вращения»: круг ≈ 0.006, квадрат 0.197,
    гексагон 0.094; None — оси симметрии нет → корпусная деталь).
    """

    extents_mm: tuple[float, float, float]
    volume_mm3: float
    area_mm2: float
    principal_inertia: tuple[float, float, float] = (0.0, 0.0, 0.0)
    is_watertight: bool = True
    radial_section_cv: float | None = None
    enclosing_diameters_mm: tuple[float, float, float] | None = None
    section_axis_xyz: tuple[float, float, float] | None = None

    @property
    def rotation_axis(self) -> Literal["x", "y", "z"] | None:
        directions: tuple[Literal["x", "y", "z"], ...] = ("x", "y", "z")
        if self.section_axis_xyz is not None:
            for name, value in zip(directions, self.section_axis_xyz, strict=True):
                if abs(value) >= 0.999:
                    return name
        return None

    @property
    def inclined_rotational_axis(self) -> bool:
        return (
            self.section_axis_xyz is not None
            and self.radial_section_cv is not None
            and self.radial_section_cv < 0.03
            and self.rotation_axis is None
        )

    @property
    def valid_for_calculation(self) -> bool:
        return (
            self.is_watertight
            and math.isfinite(self.volume_mm3)
            and self.volume_mm3 > 0
            and math.isfinite(self.area_mm2)
            and self.area_mm2 > 0
            and all(math.isfinite(axis) and axis > 0 for axis in self.extents_mm)
        )


def _holes_inner_area_mm2(request: CalculateRequestDTO) -> float:
    return sum(
        feature.count * math.pi * feature.diameter * feature.depth
        for feature in request.features
        if isinstance(feature, HoleArrayFeature)
    )


def _bore_inner_area_mm2(request: CalculateRequestDTO) -> float:
    template = request.base_template
    if isinstance(template, T2Template):
        return sum(
            math.pi * step.diameter * step.length
            for step in template.dimensions.inner_steps
        )
    if isinstance(template, T3Template):
        center = template.dimensions.center_hole_diameter
        return math.pi * center * template.dimensions.thickness
    return 0.0


def build_geometry_override(
    request: CalculateRequestDTO,
    mesh: MeshMeasurements,
    round_stock: geometry.RoundStock | None = None,
    stock_box_mm: tuple[float, float, float] | None = None,
) -> GeometryMetrics:
    """Метрики расчёта для запроса с scad_code.

    Raises:
        ValueError: сетка противоречит шаблону (v_net > v_gross заготовки
            или площадь сетки меньше суммарной площади отверстий).
    """
    if not math.isfinite(mesh.volume_mm3) or mesh.volume_mm3 <= 0:
        raise ValueError("Сетка пуста: v_net должен быть положительным")
    if not mesh.valid_for_calculation:
        raise ValueError("Для расчёта нужна замкнутая сетка с положительным объёмом")
    a_inner = _holes_inner_area_mm2(request) + _bore_inner_area_mm2(request)
    a_outer = mesh.area_mm2 - a_inner
    if a_outer < 0:
        raise ValueError(
            "Площадь сетки меньше суммарной площади отверстий и расточки — "
            "проверьте соответствие scad_code и base_template"
        )
    analytic = geometry.net_metrics(request)
    if round_stock is not None:
        length = round_stock.purchase_length_mm
        volume = round_stock.volume_mm3(length)
        analytic = replace(
            analytic,
            round_stock=round_stock,
            stock_diameter_mm=round_stock.diameter_mm,
            blank_length_mm=length,
            v_gross_mm3=volume,
            v_blank_mm3=volume,
        )
    elif stock_box_mm is not None:
        volume = math.prod(stock_box_mm)
        analytic = replace(
            analytic,
            round_stock=None,
            stock_diameter_mm=None,
            blank_length_mm=None,
            v_gross_mm3=volume,
            v_blank_mm3=volume,
        )
    if analytic.round_stock is not None and mesh.enclosing_diameters_mm is not None:
        diameter, length = geometry.round_mesh_dimensions(
            mesh.extents_mm,
            mesh.enclosing_diameters_mm,
            mesh.rotation_axis,
        )
        if not mesh.inclined_rotational_axis and (
            diameter > analytic.round_stock.diameter_mm + 0.02
            or length > analytic.round_stock.after_saw_length_mm + 0.02
        ):
            raise ValueError(
                "Модель по габаритам выходит за пределы круглой заготовки."
            )
    if analytic.v_gross_mm3 < mesh.volume_mm3:
        raise ValueError(
            "v_net сетки больше аналитической заготовки (v_gross) — "
            "увеличьте габариты base_template до bbox модели"
        )
    return replace(
        analytic,
        v_net_mm3=mesh.volume_mm3,
        a_surf_mm2=mesh.area_mm2,
        a_outer_mm2=a_outer,
        a_inner_mm2=a_inner,
    )
