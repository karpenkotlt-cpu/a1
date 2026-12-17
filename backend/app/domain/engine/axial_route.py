"""Предварительный маршрут для деталей с распознанными осевыми признаками."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import ValidationError

from app.domain.dto.route import GearDeclaration, RouteDeclarations
from app.domain.engine.geometry import RoundStock, select_round_stock
from app.domain.engine.process_planner import (
    OP_BORING,
    OP_DRILLING,
    OP_FACING,
    OP_TURNING_ROUGH,
    PART_FAMILY_ROD,
    GearParameters,
    OperationRequirements,
    ProcessPlanResult,
    RadialCut,
    RecognizedFeature,
    SlotCut,
)
from app.domain.engine.route_geometry import AxialGeometry, FaceRanges, Hole


def _scad_tolerance(code: str | None, parameter: str) -> str | None:
    if not code:
        return None
    match = re.search(
        rf"(?m)^\s*{parameter}\s*=[^;\r\n]+;[ \t]*//"
        r"[^\r\n]*?\b([A-Za-z]{1,2}[1-9][0-9]?)\b",
        code,
    )
    return match[1] if match else None


def gear_from_scad(code: str) -> GearDeclaration | None:
    """Явная аннотация или четыре скаляра параметрического описания венца."""
    tag = re.search(r"(?m)^\s*//\s*@gear\s+([^\r\n]+)", code)
    values: dict[str, str] = {}
    names = {
        "z": "teeth",
        "m_n": "module_mm",
        "beta": "helix_deg",
        "alpha_n": "pressure_angle_deg",
    }
    if tag:
        values = dict(re.findall(r"(\w+)\s*=\s*([^\s]+)", tag[1]))
    else:
        for name, value in re.findall(r"(?m)^\s*(\w+)\s*=\s*([^;\r\n]+);", code):
            if name in names:
                values[names[name]] = value.strip()
    if not set(names.values()) <= values.keys():
        return None
    # В исходном чертеже угол записан градусами + минутами/60 + секундами/3600.
    # Вычисляем только этот числовой формат, включая знак десятичного угла.
    angle = values["helix_deg"]
    fragments = angle.split("+")
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", fragments[0].strip()):
        return None
    degrees = float(fragments[0])
    for part in fragments[1:]:
        angle_part = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*/\s*(60|3600)\s*", part)
        if angle_part is None:
            return None
        degrees += float(angle_part[1]) / float(angle_part[2])
    try:
        return GearDeclaration.model_validate({**values, "helix_deg": degrees})
    except ValidationError:
        return None


def declarations_from_scad(code: str | None) -> RouteDeclarations:
    return RouteDeclarations(
        gear=gear_from_scad(code) if code else None,
        bore_tolerance=_scad_tolerance(code, "d_bore"),
        keyway_tolerance=_scad_tolerance(code, "key_w"),
    )


# Стандартные нормальные модули (ГОСТ 9563-60 / ISO 54), мм.
STANDARD_GEAR_MODULES_MM = (
    0.1,
    0.15,
    0.2,
    0.25,
    0.3,
    0.35,
    0.4,
    0.45,
    0.5,
    0.55,
    0.6,
    0.7,
    0.8,
    0.9,
    1.0,
    1.125,
    1.25,
    1.375,
    1.5,
    1.75,
    2.0,
    2.25,
    2.5,
    2.75,
    3.0,
    3.5,
    4.0,
    4.5,
    5.0,
    5.5,
    6.0,
    7.0,
    8.0,
    9.0,
    10.0,
    11.0,
    12.0,
    14.0,
    16.0,
    18.0,
    20.0,
    22.0,
    25.0,
    28.0,
    30.0,
    32.0,
    36.0,
    40.0,
    45.0,
    50.0,
)
# Угол профиля исходного контура по ГОСТ 13755-81; расчёт подменяет его
# коэффициентом НСИ GEAR_PRESSURE_ANGLE (правится технологом).
DEFAULT_GEAR_PRESSURE_ANGLE_DEG = 20.0
# Допуск привязки оценки к стандартному ряду: смещение x=±0,5 при z=20 даёт ~4%.
_MODULE_SNAP_SHARE = 0.035
# Стандартный исходный контур: высота зуба 2,25·m_n (головка 1, ножка 1,25).
_GEAR_TOOTH_HEIGHT_FACTOR = 2.25
_TOOTH_HEIGHT_TOLERANCE_SHARE = 0.25


def estimate_gear_module_mm(
    teeth: int, tip_diameter_mm: float, helix_deg: float
) -> float:
    """Нормальный модуль по диаметру вершин сетки: d_a = m_n·(z + 2·cosβ)/cosβ."""
    cos_beta = math.cos(math.radians(helix_deg))
    return tip_diameter_mm * cos_beta / (teeth + 2 * cos_beta)


def standard_gear_module_mm(module_mm: float) -> float | None:
    """Ближайший модуль стандартного ряда либо None, если оценка вне допуска."""
    nearest = min(STANDARD_GEAR_MODULES_MM, key=lambda value: abs(value - module_mm))
    if abs(nearest - module_mm) <= _MODULE_SNAP_SHARE * nearest:
        return nearest
    return None


@dataclass(frozen=True)
class GearEstimate:
    """Модуль венца, оценённый по сетке, и замечания к оценке."""

    module_mm: float
    notes: tuple[str, ...] = ()


def _ru(value: float, decimals: int = 3) -> str:
    """Число для пометки в отчёте: без хвостовых нулей, запятая как в КП."""
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return (text or "0").replace(".", ",")


def gear_module_estimate(
    teeth: int, tip_radius_mm: float, root_radius_mm: float, helix_deg: float
) -> GearEstimate:
    """Модуль по диаметру вершин с привязкой к стандартному ряду.

    Контроль по высоте зуба: стандартный исходный контур даёт 2,25·m_n;
    расхождение — признак коррекции или нестандартного зацепления.
    """
    raw = estimate_gear_module_mm(teeth, 2 * tip_radius_mm, helix_deg)
    module = standard_gear_module_mm(raw)
    notes: list[str] = []
    if module is None:
        module = round(raw, 3)
        notes.append(
            f"Оценка модуля {_ru(raw)} вне стандартного ряда — принят расчётный "
            f"модуль {_ru(module)}."
        )
    height = tip_radius_mm - root_radius_mm
    expected = _GEAR_TOOTH_HEIGHT_FACTOR * module
    if abs(height - expected) > _TOOTH_HEIGHT_TOLERANCE_SHARE * module:
        notes.append(
            f"Высота зуба по сетке {_ru(height, 2)} мм отличается от стандартной "
            f"{_ru(expected, 2)} мм (mₙ {_ru(module)}) — проверьте модуль и "
            "коррекцию по чертежу."
        )
    return GearEstimate(module_mm=module, notes=tuple(notes))


def build_axial_route(
    geo: AxialGeometry,
    volume_mm3: float,
    *,
    scad_code: str | None,
    declarations: RouteDeclarations | None,
    round_stock: RoundStock | None = None,
    default_pressure_angle_deg: float = DEFAULT_GEAR_PRESSURE_ANGLE_DEG,
) -> ProcessPlanResult:
    diameter = (
        math.ceil(max(2 * geo.radius, 2 * geo.gear.tip_radius if geo.gear else 0) * 100)
        / 100
    )
    height = geo.z_max - geo.z_min
    stock = round_stock or select_round_stock(diameter, height)
    stock_d = stock.diameter_mm
    stock_l = stock.purchase_length_mm
    stock_v = stock.volume_mm3(stock_l)
    product_bottom = geo.z_min - stock.facing_allowance_mm / 2
    product_top = geo.z_max + stock.facing_allowance_mm / 2
    raw_bottom = product_bottom - stock.saw_kerf_mm
    center = (geo.x, geo.y)
    side_setups = {1: "Токарный · сторона А (+Z)", -1: "Токарный · сторона Б (−Z)"}
    rows: list[RecognizedFeature] = []
    notes: list[str] = []
    gear: GearParameters | None = None
    bore_tolerance = (
        declarations.bore_tolerance if declarations else None
    ) or _scad_tolerance(scad_code, "d_bore")
    keyway_tolerance = (
        declarations.keyway_tolerance if declarations else None
    ) or _scad_tolerance(scad_code, "key_w")

    def ring(r0: float, r1: float, a: float, b: float) -> RadialCut:
        return RadialCut(*center, min(a, b), max(a, b), r0, r1)

    def add(
        feature_id: str,
        setup_title: str,
        operation: str,
        title: str,
        zones: tuple[RadialCut | SlotCut, ...],
        *,
        requirements: OperationRequirements | None = None,
        face_ranges: FaceRanges = (),
        depends_on: tuple[str, ...] = (),
        shown_diameter: float = 0,
        count: int = 1,
        cut_preview: bool = False,
    ) -> None:
        z0 = min((zone.z_min_mm for zone in zones), default=geo.z_min)
        z1 = max((zone.z_max_mm for zone in zones), default=geo.z_max)
        vol = sum(
            (zone.z_max_mm - zone.z_min_mm)
            * (
                math.pi * (zone.r_outer_mm**2 - zone.r_inner_mm**2)
                if isinstance(zone, RadialCut)
                else zone.width_mm * zone.radius_mm
            )
            for zone in zones
        )
        setup = (
            rows[-1].setup_number
            if rows and rows[-1].setup_title == setup_title
            else rows[-1].setup_number + 1 if rows else 1
        )
        rows.append(
            RecognizedFeature(
                step_order=10 + 5 * len(rows),
                setup_number=setup,
                operation_code=operation,
                title=title,
                z_start_mm=z0,
                z_end_mm=z1,
                diameter_mm=shown_diameter,
                length_mm=z1 - z0,
                volume_mm3=vol,
                hole_count=count,
                source_type="scad_auto" if scad_code is not None else "stl_auto",
                feature_id=feature_id,
                setup_title=setup_title,
                depends_on=depends_on,
                face_ranges=face_ranges,
                cut_zones=zones,
                show_cut_zone=cut_preview,
                requirements=requirements,
            )
        )

    turning = OperationRequirements("turning", stock_d, stock.after_saw_length_mm)
    has_saw_cut = stock.saw_kerf_mm > 0
    if has_saw_cut:
        add(
            "saw",
            "Подготовка заготовки",
            "sawing",
            f"Отрезка заготовки Ø{stock_d:g} с учётом ширины реза",
            (ring(0, stock_d / 2, raw_bottom, product_bottom),),
            requirements=OperationRequirements("sawing", stock_d, stock_l),
            cut_preview=True,
        )

    recesses = {recess.side: recess for recess in geo.recesses}
    body_dependencies: list[str] = []
    facing_a = "face-a"
    add(
        facing_a,
        side_setups[1],
        OP_FACING,
        "Подрезка торца А · создание базы",
        (ring(0, stock_d / 2, geo.z_max, product_top),),
        requirements=turning,
        depends_on=("saw",) if has_saw_cut else (),
        cut_preview=True,
    )
    if geo.bore:
        bore_d = round(geo.bore.circle.radius * 2, 1)
        # Предложение по форме заготовки под расточку. Статус инструмента
        # определяется отдельно из паспорта конкретного рабочего центра.
        drill_d = max(1.0, math.floor(bore_d * 0.75 / 5) * 5)
        rough_d = max(drill_d, bore_d - 1.0)
        axial_run = product_top - product_bottom
        add(
            "bore-pilot",
            side_setups[1],
            OP_DRILLING,
            f"Предсверление Ø{drill_d:g} под расточку Ø{bore_d:g}",
            (ring(0, drill_d / 2, product_bottom, geo.z_max),),
            requirements=replace(
                turning,
                process="drilling",
                tool_diameter_mm=drill_d,
                reach_mm=axial_run,
            ),
            shown_diameter=drill_d,
            depends_on=(facing_a,),
            cut_preview=True,
        )
        if rough_d > drill_d:
            add(
                "bore-rough",
                side_setups[1],
                OP_BORING,
                f"Подготовительная расточка до Ø{rough_d:g}",
                (ring(drill_d / 2, rough_d / 2, product_bottom, geo.z_max),),
                requirements=replace(
                    turning,
                    process="boring",
                    tool_diameter_mm=rough_d,
                    reach_mm=axial_run,
                ),
                depends_on=("bore-pilot",),
                cut_preview=True,
            )

    rim_radius = max(geo.radius, diameter / 2)
    mid = (geo.z_min + geo.z_max) / 2
    for side, suffix in ((1, "a"), (-1, "b")):
        setup = side_setups[side]
        facing_id = f"face-{suffix}"
        end = geo.z_max if side > 0 else geo.z_min
        if side < 0:
            add(
                facing_id,
                setup,
                OP_FACING,
                "Подрезка торца Б после перебазирования",
                (ring(0, stock_d / 2, product_bottom, end),),
                requirements=turning,
                depends_on=(body_dependencies[-1],),
                cut_preview=True,
            )
        recess = recesses.get(side)
        profile_id = f"profile-{suffix}"
        outer_zones = [ring(rim_radius, stock_d / 2, mid, end)]
        if recess is not None:
            # Ступица доступна с торца за пределами обода, где резец
            # не может коснуться зубчатого венца.
            rim_edge = (
                (geo.gear.z_max if side > 0 else geo.gear.z_min)
                if geo.gear
                else recess.mouth_z
            )
            if abs(end - mid) > abs(rim_edge - mid) + 1:
                outer_zones.append(ring(recess.inner_radius, rim_radius, rim_edge, end))
        add(
            profile_id,
            setup,
            OP_TURNING_ROUGH,
            f"Контурное точение тела · сторона {suffix.upper()}",
            tuple(outer_zones),
            requirements=turning,
            depends_on=(
                (
                    "bore-rough"
                    if side > 0 and geo.bore and rough_d > drill_d
                    else "bore-pilot" if side > 0 and geo.bore else facing_id
                ),
            ),
            cut_preview=True,
        )
        body_dependencies.append(profile_id)
        if recess is not None:
            recess_id = f"recess-{suffix}"
            add(
                recess_id,
                setup,
                "face_recess",
                f"Кольцевая торцевая выборка Ø{2 * recess.inner_radius:.0f}"
                f"…Ø{2 * recess.outer_radius:.0f} · сторона {suffix.upper()}",
                (
                    ring(
                        recess.inner_radius,
                        recess.outer_radius,
                        recess.bottom_z,
                        recess.mouth_z,
                    ),
                ),
                requirements=replace(
                    turning,
                    process="face_recess",
                    first_cut_diameter_mm=round(recess.outer_radius * 2, 1),
                    reach_mm=abs(recess.mouth_z - recess.bottom_z),
                ),
                face_ranges=recess.faces,
                depends_on=(profile_id,),
            )
            body_dependencies[-1] = recess_id
        if side < 0 and geo.bore:
            bore_finish = ring(rough_d / 2, bore_d / 2, geo.z_min, geo.z_max)
            deps = (
                body_dependencies[-1],
                "bore-rough" if rough_d > drill_d else "bore-pilot",
            )
            add(
                "bore-finish",
                setup,
                OP_BORING,
                f"Чистовая обработка посадочного отверстия Ø{bore_d:g}"
                + (f" {bore_tolerance}" if bore_tolerance else ""),
                (bore_finish,),
                requirements=replace(
                    turning,
                    process="boring",
                    tool_diameter_mm=bore_d,
                    reach_mm=height,
                ),
                face_ranges=geo.bore.faces,
                depends_on=deps,
                shown_diameter=bore_d,
            )

    # Одинаковые диаметры и интервалы сведены в один переход. Положение
    # каждого отверстия сохраняется в собственной зоне в координатах STL.
    groups: dict[tuple[float, float, float], list[Hole]] = {}
    for hole in geo.holes:
        key = (
            round(hole.circle.radius * 2, 1),
            round(hole.z_min, 2),
            round(hole.z_max, 2),
        )
        groups.setdefault(key, []).append(hole)
    downstream = OperationRequirements("drilling", diameter, height)
    for index, ((d, z_lo, z_hi), holes) in enumerate(sorted(groups.items()), 1):
        length = z_hi - z_lo
        valid_zones = tuple(
            RadialCut(h.circle.x, h.circle.y, z_lo, z_hi, 0, d / 2) for h in holes
        )
        add(
            f"drill-pattern-{index}",
            "Сверлильный · по открытой поверхности",
            "drill_pattern",
            f"{len(holes)} × Ø{d:g} сквозь {length:g} мм",
            valid_zones,
            requirements=replace(
                downstream,
                tool_diameter_mm=d,
                reach_mm=min(geo.z_max - z_lo, z_hi - geo.z_min) + d * 0.2,
            ),
            face_ranges=tuple(sorted(span for h in holes for span in h.faces)),
            depends_on=tuple(body_dependencies),
            shown_diameter=d,
            count=len(holes),
        )

    if geo.keyway and geo.bore:
        keyway = geo.keyway
        width = round(keyway.width, 1)
        add(
            "keyway",
            "Шпоночная операция",
            "keyway",
            f"Обработка внутреннего шпоночного паза {width:g}"
            + (f" {keyway_tolerance}" if keyway_tolerance else " мм"),
            (
                SlotCut(
                    *center,
                    geo.z_min,
                    geo.z_max,
                    width,
                    keyway.radius,
                    keyway.angle_rad,
                ),
            ),
            requirements=replace(
                downstream,
                process="keyway",
                reach_mm=height,
                slot_width_mm=width,
                tool_diameter_mm=bore_d,
            ),
            face_ranges=keyway.faces,
            depends_on=("bore-finish",),
        )
    if geo.gear:
        gear_geom = geo.gear
        declaration = declarations.gear if declarations else None
        source: Literal["mesh", "manual", "scad"] = "manual" if declaration else "scad"
        if declaration is None and scad_code:
            declaration = gear_from_scad(scad_code)
        if declaration and (
            declaration.teeth != gear_geom.teeth
            or abs(declaration.helix_deg - gear_geom.helix_deg) > 1.5
        ):
            notes.append(
                "Параметры венца расходятся с сеткой по числу зубьев или углу."
            )
            declaration = None
        # Параметры венца без объявления чертежа: модуль оценивается по
        # диаметру вершин сетки, угол профиля принимается по умолчанию (НСИ).
        estimate: GearEstimate | None = None
        if declaration is not None:
            module_mm: float | None = declaration.module_mm
            pressure_angle: float | None = declaration.pressure_angle_deg
        else:
            estimate = gear_module_estimate(
                gear_geom.teeth,
                gear_geom.tip_radius,
                gear_geom.root_radius,
                gear_geom.helix_deg,
            )
            module_mm = estimate.module_mm
            pressure_angle = default_pressure_angle_deg
        gear = GearParameters(
            teeth=gear_geom.teeth,
            width_mm=round(gear_geom.z_max - gear_geom.z_min, 2),
            helix_deg=round(
                declaration.helix_deg if declaration else gear_geom.helix_deg, 4
            ),
            module_mm=module_mm,
            pressure_angle_deg=pressure_angle,
            source=source if declaration else "mesh",
        )
        if estimate is not None:
            notes.append(
                f"Модуль венца mₙ {_ru(estimate.module_mm)} оценён по диаметру "
                f"вершин сетки; угол профиля {_ru(default_pressure_angle_deg)}° "
                "принят по умолчанию — сверьте с чертежом."
            )
            notes.extend(estimate.notes)
        gear_deps = (
            (*body_dependencies, "bore-finish")
            if geo.bore
            else tuple(body_dependencies)
        )
        add(
            "gear",
            "Зубонарезной · по подготовленным базам",
            "gear_cutting",
            f"Нарезание {gear.teeth} зубьев · венец {gear.width_mm:g} мм",
            (
                ring(
                    gear_geom.root_radius, rim_radius, gear_geom.z_min, gear_geom.z_max
                ),
            ),
            requirements=replace(
                downstream,
                process="gear_cutting",
                reach_mm=gear.width_mm,
                gear_module_mm=gear.module_mm,
                gear_helix_deg=gear.helix_deg,
                gear_pressure_angle_deg=gear.pressure_angle_deg,
            ),
            face_ranges=gear_geom.faces,
            depends_on=gear_deps,
        )
    elif declarations and declarations.gear:
        notes.append(
            "Венец не подтверждён сечениями сетки. Проверьте ориентацию и модель."
        )
    if geo.bore:
        notes.append(
            "Допуск посадки, базы и контроль сверяются с чертежом перед утверждением."
        )
    return ProcessPlanResult(
        part_family=PART_FAMILY_ROD,
        needs_reposition=True,
        recommended_aux_codes=("deburring", "qc"),
        features=tuple(rows),
        stock_diameter_mm=stock_d,
        stock_length_mm=stock_l,
        blank_volume_mm3=stock_v,
        net_volume_mm3=volume_mm3,
        removed_volume_mm3=max(0, stock_v - volume_mm3),
        stock_center_xy=center,
        stock_z_start_mm=raw_bottom,
        mesh_face_count=geo.face_count,
        gear=gear,
        bore_tolerance=bore_tolerance if geo.bore else None,
        keyway_tolerance=keyway_tolerance if geo.keyway else None,
        diagnostics=tuple(notes),
    )
