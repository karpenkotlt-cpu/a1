"""Чистое ядро MODEL-режима (план «замены шаблонов на модели», Фаза M2).

Три стадии Delta-конвейера дают здесь только числа — компиляции выполняет
инфраструктура (app/services/model_pipeline.py):

- S0 «заготовка»: ``stock_metrics`` — стратегия припусков (прокат/литьё/доработка);
- S1 «база»: ``detect_morphology`` — тело вращения (токарная) vs корпусная
  (фрезерная) по главным моментам инерции сетки; ``model_operation_codes`` —
  маршрут без шаблона;
- S2 «фичи»: ``approach_vector``/``setup_analysis`` — вектор подхода
  инструмента по углам Эйлера, подсчёт установов и признак 4/5-й оси.

Никаких магических нормативов: времена и деньги считает costing.py по ставкам
из БД; здесь только геометрическая логика.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass

from app.domain.dto.calculation import CsgFeatureDTO, SurfaceTagDTO
from app.domain.engine.feature_validate import PrimitiveValidationError
from app.domain.engine.geometry import (
    RoundStock,
    round_mesh_dimensions,
    standard_stock_diameter_mm,
    stock_box_dimensions,
    validate_physical_geometry,
)
from app.domain.machining_norms import MACHINING_NORMS_V1

MORPHOLOGY_TURNING = "ROTATIONAL_TURNING"
MORPHOLOGY_MILLING = "PRISMATIC_MILLING"

# Два главных момента инерции совпадают в пределах 4% — кандидат на тело
# вращения (fallback-критерий источника; основной — сечение ниже).
ROTATIONAL_TOLERANCE = MACHINING_NORMS_V1.rotational_inertia_relative_tolerance
# CV радиуса внешнего контура сечения ⟂ оси: круг ≤ ~0.02 (включая грубые
# $fn=24), квадрат 0.197, гексагон 0.094 — порог уверенно между ними.
ROTATIONAL_SECTION_CV = MACHINING_NORMS_V1.rotational_section_cv_limit
# Бакет вектора подхода: направляющие косинусы, округлённые до 0.01
VECTOR_ROUND_DIGITS = MACHINING_NORMS_V1.approach_vector_round_digits
# Вектор параллелен главной оси, если |cos| >= 0.995 (после округления ±1.0)
AXIS_ALIGNED_COS = MACHINING_NORMS_V1.approach_axis_aligned_cos
# Радиус осевой зоны: отверстие в центре (под расточку) — |x|,|y| меньше этого
AXIAL_ZONE_MM = MACHINING_NORMS_V1.axial_bore_origin_tolerance_mm

OperationCodes = tuple[str, str | None]


@dataclass(frozen=True)
class StockMetrics:
    v_gross_mm3: float
    v_removed_base_mm3: float
    # Этап 1: прокат по ГОСТ для тел вращения (BAR); None — плита/литьё
    stock_diameter_mm: float | None = None
    blank_length_mm: float | None = None
    round_stock: RoundStock | None = None
    box_mm: tuple[float, float, float] | None = None


@dataclass(frozen=True)
class FeatureCut:
    """Дельта одной CSG-фичи из intersection(): объём стружки и площадь."""

    v_cut_mm3: float
    a_cut_mm2: float


@dataclass(frozen=True)
class SetupPlan:
    required_setups_count: int
    requires_5axis: bool


def detect_morphology(
    principal_inertia: tuple[float, float, float],
    radial_section_cv: float | None = None,
) -> str:
    """Тело вращения vs корпусная деталь.

    Основной критерий — CV радиуса внешнего контура сечения ⟂ оси
    симметрии (снимается инфраструктурой по сетке): круг → TURNING,
    квадрат/гексагон → MILLING. Моменты инерции — fallback (квадратный
    бокс имеет Ix=Iy, поэтому инерция сама по себе квадрат не отличает
    от цилиндра).
    """
    if radial_section_cv is not None:
        return (
            MORPHOLOGY_TURNING
            if radial_section_cv < ROTATIONAL_SECTION_CV
            else MORPHOLOGY_MILLING
        )
    components = sorted(max(c, 0.0) for c in principal_inertia)
    if components[-1] <= 0.0:
        return MORPHOLOGY_MILLING
    diffs = (
        abs(components[0] - components[1]),
        abs(components[1] - components[2]),
    )
    base = max(components[1], 1e-9)
    return (
        MORPHOLOGY_TURNING
        if min(diffs) / base < ROTATIONAL_TOLERANCE
        else MORPHOLOGY_MILLING
    )


def stock_metrics(
    strategy: str,
    *,
    v_base_mm3: float,
    v_final_mm3: float,
    a_base_mm2: float,
    extents_mm: tuple[float, float, float],
    allowance_mm: float,
    rotational: bool,
    round_stock: RoundStock | None = None,
    plate_dimensions_mm: tuple[float, float, float] | None = None,
) -> StockMetrics:
    """Заготовка стадии S0 по стратегии.

    Дельта 1 (черновое формообразование) = v_gross − v_base; металл фич
    (Дельта 2) в ней не участвует — их время считается отдельно по вырезам.
    Материал: m_gross из v_gross, m_net из v_final (готовая деталь).

    - BAR_OR_PLATE: конверт с припуском вокруг габаритов (тело вращения —
      кругляк ГОСТ: Ø из поперечной пары × длина вдоль фактической оси
      вращения, которая определяется по поперечной паре габаритов — лежачий
      вал тоже даёт пруток, а не диск; призматическое — плита).
      Ограничение: при v_gross < v_base сервис обязан отказать;
    - CASTING_FORGING: снимается только литейная корка — площадь × припуск;
    - REWORK_ONLY: заготовка = исходная деталь заказчика, покупного материала нет.
    """
    if strategy == "REWORK_ONLY":
        validate_physical_geometry(v_final_mm3, v_base_mm3, a_base_mm2)
        return StockMetrics(v_gross_mm3=v_base_mm3, v_removed_base_mm3=0.0)
    if strategy == "CASTING_FORGING":
        v_removed = a_base_mm2 * allowance_mm
        return StockMetrics(
            v_gross_mm3=v_base_mm3 + v_removed, v_removed_base_mm3=v_removed
        )
    if rotational:
        stock = round_stock
        if stock is None:
            d_part, l_part = round_mesh_dimensions(extents_mm)
            stock = RoundStock(
                standard_stock_diameter_mm(d_part + 2.0 * allowance_mm),
                l_part,
                facing_allowance_mm=2.0 * allowance_mm,
            )
        l_stock = stock.purchase_length_mm
        v_gross = stock.volume_mm3(l_stock)
        return StockMetrics(
            v_gross_mm3=v_gross,
            v_removed_base_mm3=max(0.0, v_gross - v_base_mm3),
            stock_diameter_mm=stock.diameter_mm,
            blank_length_mm=l_stock,
            round_stock=round_stock,
        )
    if plate_dimensions_mm is not None:
        for axis, stock_side, part_side in zip(
            "XYZ", plate_dimensions_mm, extents_mm, strict=True
        ):
            if stock_side < part_side and not math.isclose(
                stock_side, part_side, rel_tol=0.0, abs_tol=0.0001
            ):
                raise ValueError(
                    f"Заготовка по оси {axis} меньше детали "
                    f"({stock_side:g} мм при габарите {part_side:g} мм)."
                )
    box = plate_dimensions_mm or stock_box_dimensions(extents_mm, allowance_mm)
    volume = math.prod(box)
    return StockMetrics(
        v_gross_mm3=volume,
        v_removed_base_mm3=max(0.0, volume - v_base_mm3),
        box_mm=box,
    )


def approach_vector(
    rotate_xyz: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Вектор оси инструмента (базовый — вдоль Z) по углам rotate() OpenSCAD.

    Эмпирически проверено (OpenSCAD 2026.11.01, тест-иглы): rotate([rx,ry,rz])
    применяет повороты вокруг X, затем Y, затем Z, т.е. M = Rz·Ry·Rx.
    Последний поворот применяется вокруг мировой Z, в том числе к уже
    наклонённой оси инструмента.
    Округление до 0.01 — бакет для подсчёта установов.
    """
    rx, ry, rz = (math.radians(angle) for angle in rotate_xyz)
    cos_rx = math.cos(rx)
    x, y = cos_rx * math.sin(ry), -math.sin(rx)
    cos_rz, sin_rz = math.cos(rz), math.sin(rz)
    return (
        round(x * cos_rz - y * sin_rz, VECTOR_ROUND_DIGITS),
        round(x * sin_rz + y * cos_rz, VECTOR_ROUND_DIGITS),
        round(cos_rx * math.cos(ry), VECTOR_ROUND_DIGITS),
    )


def setup_analysis(
    csg_features: tuple[CsgFeatureDTO, ...],
) -> SetupPlan:
    """Число уникальных направлений подхода = число установов (переворотов).

    Базовый установ (сверху, +Z) есть всегда — как в источнике; фича с тем
    же вектором нового установа не требует. Противоположные вектора — разные
    установы (деталь переворачивается). Направление вне главных осей →
    нужна 4/5-я ось или синусные тиски.
    """
    vectors = {approach_vector(feature.rotate_xyz) for feature in csg_features}
    for feature in csg_features:
        if feature.pattern_kind == "ANGULAR" and feature.pattern_count > 1:
            rx, ry, rz = feature.rotate_xyz
            vectors.update(
                approach_vector((rx, ry, rz + n * 360.0 / feature.pattern_count))
                for n in range(1, feature.pattern_count)
            )
    vectors.add((0.0, 0.0, 1.0))
    requires_5axis = any(
        max(abs(c) for c in vector) < AXIS_ALIGNED_COS
        for vector in vectors
        if vector != (0.0, 0.0, 1.0)
    )
    return SetupPlan(required_setups_count=len(vectors), requires_5axis=requires_5axis)


def axial_bore_present(
    csg_features: tuple[CsgFeatureDTO, ...],
    tag_features: tuple[SurfaceTagDTO, ...],
) -> bool:
    """Осевая расточка: CSG-отверстие/расточка на оси (|x|,|y| < 0.5 мм)
    или тег BORE — включает TURN_CNC_INT в маршрут (аналог inner_steps T2)."""
    axial_csg = any(
        feature.process_type in ("DRILL_HOLE", "BORE_H7")
        and abs(feature.translate_xyz[0]) < AXIAL_ZONE_MM
        and abs(feature.translate_xyz[1]) < AXIAL_ZONE_MM
        for feature in csg_features
    )
    return axial_csg or any(tag.surface_kind == "BORE" for tag in tag_features)


def model_operation_codes(
    morphology: str,
    has_axial_bore: bool,
) -> OperationCodes:
    """Маршрут MODEL-режима: (главная операция, расточка | None).

    Зеркалит TEMPLATE_OPERATION/INNER_OPERATION calculation_service:
    токарная морфология → TURN_CNC_EXT (+TURN_CNC_INT при осевой расточке),
    корпусная → MILL_CNC_FACE.
    """
    if morphology == MORPHOLOGY_TURNING:
        return ("TURN_CNC_EXT", "TURN_CNC_INT" if has_axial_bore else None)
    return ("MILL_CNC_FACE", None)


def analytic_cut(primitive: str, pattern_count: int) -> FeatureCut:
    """Аналитический объём/площадь стенок примитива (для declare=EXISTING).

    Фича уже в геометрии модели — intersection пуст, поэтому её вклад в
    съём заготовки считается по примитиву: цилиндр V = π/4·d²·h, конус
    V = π·h·(d1²+d1·d2+d2²)/12, r → d=2r, куб V = L·W·H; стенки (для
    a_inner расточек) — боковая поверхность.
    """
    import re

    text = primitive.strip()
    pairs: dict[str, float] = {}

    def num(value: str) -> float:
        return float(value)

    if text.startswith("cylinder"):
        if not re.fullmatch(
            r"cylinder\s*\(\s*(?:h|d1|d2|d|r)\s*=\s*\d+(?:\.\d+)?"
            r"(?:\s*,\s*(?:h|d1|d2|d|r)\s*=\s*\d+(?:\.\d+)?)*\s*\)",
            text,
        ):
            raise PrimitiveValidationError(f"Примитив не распознан: {text}")
        for key, value in re.findall(r"(h|d1|d2|d|r)\s*=\s*(\d+(?:\.\d+)?)", text):
            pairs[key] = num(value)
        if "h" not in pairs:
            raise PrimitiveValidationError("cylinder требует h=: " + text)
        h = pairs["h"]
        d1 = pairs.get("d1")
        d2 = pairs.get("d2")
        single_d = pairs.get("d")
        radius = pairs.get("r")
        if d1 is not None and d2 is not None:
            bottom, top = d1, d2
        elif d1 is not None:
            bottom = top = d1
        elif d2 is not None:
            bottom = top = d2
        elif single_d is not None:
            bottom = top = single_d
        elif radius is not None:
            bottom = top = 2.0 * radius
        else:
            raise PrimitiveValidationError("cylinder требует d=/d1=/d2=/r=: " + text)
        volume = math.pi * h * (bottom * bottom + bottom * top + top * top) / 12.0
        wall = math.pi * (bottom + top) / 2.0 * h
        return FeatureCut(
            v_cut_mm3=volume * pattern_count, a_cut_mm2=wall * pattern_count
        )

    cube = re.fullmatch(
        r"cube\s*\(\s*\[(?P<l>\d+(?:\.\d+)?),\s*(?P<w>\d+(?:\.\d+)?),"
        r"\s*(?P<h>\d+(?:\.\d+)?)\]\s*\)",
        text,
    )
    if cube:
        length, width, height = (float(cube.group(k)) for k in ("l", "w", "h"))
        wall = 2.0 * (length + width) * height  # боковые стенки выреза
        return FeatureCut(
            v_cut_mm3=length * width * height * pattern_count,
            a_cut_mm2=wall * pattern_count,
        )
    raise PrimitiveValidationError(f"Примитив не распознан: {text}")


def bores_inner_area_mm2(
    cuts: Mapping[str, FeatureCut],
    csg_features: tuple[CsgFeatureDTO, ...],
    tag_features: tuple[SurfaceTagDTO, ...],
) -> float:
    """Внутренняя площадь: боковая поверхность осевых/расточных CSG-вырезов
    (a_cut из intersection) + площадь тегов BORE. Тарифицируется как
    INNER_OPERATION; остальное — a_outer = a_final − a_inner."""
    inner = sum(
        cuts.get(feature.feature_id, FeatureCut(0.0, 0.0)).a_cut_mm2
        for feature in csg_features
        if feature.process_type in ("DRILL_HOLE", "BORE_H7")
    )
    inner += sum(
        tag.manual_area_dm2 * 10000.0
        for tag in tag_features
        if tag.surface_kind == "BORE"
    )
    return inner
