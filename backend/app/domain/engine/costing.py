import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CalculationChargeDTO,
    CalculationResultDTO,
    CalculationTimeLineDTO,
    CooperationBreakdownDTO,
    CsgFeatureDTO,
    HoleArrayFeature,
    MachiningMassBalanceDTO,
    OperationBreakdownDTO,
    ProfileZoneDTO,
    RectPocketFeature,
    SurfaceTagDTO,
    T1Template,
    T2Template,
    T3Template,
)
from app.domain.dto.time_norms import TimeSourceDTO
from app.domain.dto.tool_registry import ToolRegistryItemDTO
from app.domain.engine import geometry
from app.domain.engine.aps import CapacityFund
from app.domain.engine.feature_pipeline import FeatureCut, StockMetrics
from app.domain.engine.feature_validate import cylinder_height_mm
from app.domain.engine.tool_registry_costing import (
    item_usage_rate,
    registry_cost_factors,
    registry_item_for_ledger,
)
from app.domain.machining_norms import MACHINING_NORMS_V1 as NORMS

MONEY_QUANT = Decimal("0.01")
ZERO = Decimal(0)
ToolKit = tuple[ToolRegistryItemDTO, ...]


def peck_drilling_factor(
    depth_mm: float, diameter_mm: float
) -> tuple[float, str | None]:
    """Повышающий коэффициент времени глубокого сверления + риск."""
    if diameter_mm <= 0:
        return 1.0, None
    ratio = depth_mm / diameter_mm
    if ratio > NORMS.drill_critical_ld:
        return (
            NORMS.drill_critical_multiplier,
            "Глубокое сверление (L/D > 5): риск увода и поломки инструмента",
        )
    if ratio > NORMS.drill_medium_ld:
        return NORMS.drill_medium_multiplier, None
    return 1.0, None


def finish_pass_multiplier(
    surface_roughness_ra: float | None, reference_multiplier: float
) -> float:
    """Коэффициент чистового прохода при Ra <= 1.6 (справочник ROUGHNESS)."""
    if surface_roughness_ra is not None and surface_roughness_ra <= (
        NORMS.finish_ra_limit_um
    ):
        return reference_multiplier
    return 1.0


def _template_step_delta_mm(request: CalculateRequestDTO) -> float | None:
    """Перепад диаметров ступеней (только тела вращения); None — нет ступеней."""
    template = request.base_template
    if isinstance(template, T1Template):
        diameters = [step.diameter for step in template.dimensions.steps]
    elif isinstance(template, T2Template):
        diameters = [step.diameter for step in template.dimensions.outer_steps]
    else:
        return None
    if len(diameters) < 2:
        return None
    return max(diameters) - min(diameters)


def _phase_split_needed(request: CalculateRequestDTO, kim: float | None) -> bool:
    """Черновая/чистовая фазы: КИМ < 0.60 или перепад ступеней > 30 мм."""
    if not isinstance(request.base_template, T1Template | T2Template):
        return False
    delta = _template_step_delta_mm(request)
    return (kim is not None and kim < NORMS.phase_split_kim) or (
        delta is not None and delta > NORMS.phase_split_diameter_delta_mm
    )


def template_setup_count(request: CalculateRequestDTO) -> int:
    """Число установов детали (TEMPLATE-режим).

    Вал (T1) обрабатывается с двух торцов — 2 установа; втулка/фланец — 1.
    Фрезерные элементы (пазы RECT_POCKET) на телах вращения — дополнительный
    установ на фрезерном центре. В MODEL-режиме установы считает
    feature_pipeline.setup_analysis.
    """
    template = request.base_template
    if template is None:
        return 1
    setups = 2 if isinstance(template, T1Template) else 1
    has_milling_features = any(
        isinstance(feature, RectPocketFeature) for feature in request.features
    )
    if (
        isinstance(template, T1Template | T2Template | T3Template)
        and has_milling_features
    ):
        setups += 1
    return setups


@dataclass(frozen=True)
class DrillingBand:
    diameter_from_mm: float
    diameter_to_mm: float
    carbide_feed_mm_min: float
    hss_feed_mm_min: float = 0.0


@dataclass(frozen=True)
class ToolBasketRate:
    operation_group: str
    tool_set_cost: Decimal
    tool_life_min: float
    regrindable: bool = False
    diameter_from_mm: float | None = None
    diameter_to_mm: float | None = None


@dataclass(frozen=True)
class OperationRates:
    code: str
    name: str
    q_rough_cm3_min: float
    s_finish_dm2_min: float
    setup_time_min: float
    machine_rate_per_min: Decimal
    work_center_group: str = ""


@dataclass(frozen=True)
class AuxiliaryRate:
    code: str
    name: str
    fixed_time_min: float
    rate_per_min: Decimal


@dataclass(frozen=True)
class CooperationRate:
    """Услуга кооперации, разрешённая Services из справочника (без БД)."""

    service_id: int
    name: str
    unit: str  # KG | DM2 | METER | PIECE
    price_per_unit: Decimal
    min_lot_qty: Decimal = Decimal("0")


@dataclass(frozen=True)
class ZoneRate:
    """Ставки операции профильной зоны (PROFILE_ZONE): резолвятся сервисом
    из справочника по operation_code (зубофрезерование и т.п.)."""

    code: str
    name: str
    q_rough_cm3_min: float
    s_finish_dm2_min: float
    setup_time_min: float
    machine_rate_per_min: Decimal
    basket: ToolBasketRate | None = None
    work_center_group: str = ""
    shares_setup: bool = False
    drill_kits: tuple[ToolKit, ...] = ()
    step_kits: tuple[ToolKit, ...] = ()


@dataclass(frozen=True)
class MasterDataRates:
    main: OperationRates
    inner: OperationRates | None = None
    kit_multiplier: float = 1.0
    tolerance_rules: tuple[tuple[str, str | None, float], ...] = ()
    drilling_bands: tuple[DrillingBand, ...] = ()
    auxiliary: tuple[AuxiliaryRate, ...] = ()
    main_basket: ToolBasketRate | None = None
    inner_basket: ToolBasketRate | None = None
    drill_baskets: tuple[ToolBasketRate, ...] = ()
    cooperation: tuple[CooperationRate, ...] = ()
    # Динамическая маржа APS: margin_eff = margin_percent × margin_multiplier
    margin_multiplier: float = 1.0
    capacity_utilization_percent: float | None = None
    bottleneck_group: str | None = None
    # MODEL-режим: наценка наладки на 4/5-ю ось (CoefficientType.SETUP_5AXIS,
    # строка DEFAULT; отсутствие строки = 1.0 — цены не меняются молча)
    setup_5axis_multiplier: float = 1.0
    # MODEL-режим, PROFILE_ZONE: ставки операций зон по operation_code
    zones: tuple[ZoneRate, ...] = ()
    # Этап 2: повышающий коэффициент чистового прохода при Ra <= 1.6
    # (CoefficientType.ROUGHNESS, код DEFAULT; отсутствие строки = 1.0)
    finish_ra_multiplier: float = 1.0
    missing_normatives: tuple[str, ...] = ()
    unpriced_resource_codes: frozenset[str] = frozenset()
    priced_centers: tuple[tuple[str, tuple[str, ...]], ...] = ()
    capacity_funds: tuple[tuple[str, CapacityFund], ...] = ()
    registry_drills: tuple[ToolRegistryItemDTO, ...] = ()
    tool_kits: tuple[tuple[str, ToolKit], ...] = ()


@dataclass(frozen=True)
class RouteDrilling:
    diameter_mm: float
    depth_mm: float
    count: int


@dataclass(frozen=True)
class RouteCostZone:
    code: str
    name: str
    volume_mm3: float
    area_mm2: float
    setups: int
    pending_reason: str | None = None
    step_ids: tuple[str, ...] = ()
    drills: tuple[RouteDrilling, ...] = ()
    shares_setup: bool = False
    saw_area_mm2: float | None = None
    step_amounts: tuple[tuple[float, float], ...] = ()  # мм³ и мм² по step_ids.
    # Готовая норма времени от маршрута (зубофрезерование по модулю, зубьям и
    # ширине венца) вместо съёма по Q/S; basis — расшифровка для отчёта.
    norm_time_min: float | None = None
    norm_basis: str | None = None
    # Норма только по площади (электроэрозионная вырезка): время даёт S,
    # съём по Q не считается.
    surface_norm: bool = False
    norm_time_source: TimeSourceDTO | None = None


@dataclass(frozen=True)
class ModelCostingInputs:
    """Готовые замеры Delta-конвейера (без нормативов): чистые числа,
    снятые инфраструктурой (model_pipeline) с сеток стадий S1/S2/S2'."""

    v_base_mm3: float
    a_base_mm2: float
    v_final_mm3: float
    a_final_mm2: float
    stock: StockMetrics
    cuts: Mapping[str, FeatureCut]
    a_inner_mm2: float
    morphology: str
    setups: int
    requires_5axis: bool
    route_zones: tuple[RouteCostZone, ...] = ()
    unallocated_volume_mm3: float = 0.0
    face_step_ids: tuple[str, ...] = ()


def _carbide_feed(diameter: float, bands: tuple[DrillingBand, ...]) -> float | None:
    for band in bands:
        if band.diameter_from_mm <= diameter <= band.diameter_to_mm:
            return band.carbide_feed_mm_min
    return None


def _drill_feed(
    diameter: float,
    drill_type: str,
    bands: tuple[DrillingBand, ...],
) -> float | None:
    for band in bands:
        if band.diameter_from_mm <= diameter <= band.diameter_to_mm:
            return (
                band.carbide_feed_mm_min
                if drill_type == "CARBIDE"
                else band.hss_feed_mm_min
            )
    return None


def _drill_basket_for(
    diameter: float,
    drill_type: str,
    baskets: tuple[ToolBasketRate, ...],
) -> ToolBasketRate | None:
    prefix = "DRILL_CARBIDE" if drill_type == "CARBIDE" else "DRILL_HSS"
    for basket in baskets:
        if basket.operation_group != prefix:
            continue
        if (
            basket.diameter_from_mm is not None
            and basket.diameter_to_mm is not None
            and basket.diameter_from_mm <= diameter <= basket.diameter_to_mm
        ):
            return basket
    return None


def _decimal(value: float) -> Decimal:
    return Decimal(str(value))


def _basket_minute_cost(basket: ToolBasketRate) -> Decimal:
    """₽/мин резания с учётом переточек монолитного ТС (K_regrind=0.6, 2 цикла)."""
    if basket.regrindable:
        life_multiplier = 1 + NORMS.tool_regrind_count
        cost_multiplier = (
            1 + NORMS.tool_regrind_replacement_fraction * NORMS.tool_regrind_count
        )
        return (
            basket.tool_set_cost
            * cost_multiplier
            / (_decimal(basket.tool_life_min) * life_multiplier)
        )
    return basket.tool_set_cost / _decimal(basket.tool_life_min)


def _tool_charge(minutes: float, basket: ToolBasketRate, wear: Decimal) -> Decimal:
    return (
        _decimal(minutes)
        * _basket_minute_cost(basket)
        * wear
        * NORMS.tool_replacement_multiplier
    )


def _kit_charge(kit: ToolKit, minutes: float, wear: Decimal, holes: int = 0) -> Decimal:
    items = {entry.id: entry for entry in kit}
    time = _decimal(minutes)
    charge = ZERO
    for entry in kit:
        if entry.resource_unit == "holes":
            basis = Decimal(holes)
        elif entry.resource_unit == "insert_changes":
            assert entry.linked_insert_id is not None
            basis = time / items[entry.linked_insert_id].resource
        else:
            basis = time
        charge += basis * item_usage_rate(
            registry_item_for_ledger(entry), registry_cost_factors(entry, wear)
        )
    return charge


def _operation_tool_cost(
    code: str,
    minutes: float,
    wear: Decimal,
    kits: dict[str, ToolKit],
    basket: ToolBasketRate | None,
    missing: list[str],
    *,
    extra_required_minutes: float = 0.0,
) -> Decimal:
    if kit := kits.get(code):
        return _kit_charge(kit, minutes, wear)
    if basket is not None:
        return _tool_charge(minutes, basket, wear)
    if minutes + extra_required_minutes > 0:
        missing.append(f"Укажите инструментальную корзину {code} в НСИ.")
    return ZERO


def _kit_source(*kits: ToolKit) -> str | None:
    names = dict.fromkeys(entry.designation for kit in kits for entry in kit)
    return "Реестр инструмента · " + ", ".join(names) if names else None


def _drill_tool_charge(
    drill: RouteDrilling,
    drill_type: str,
    minutes: float,
    rates: MasterDataRates,
    wear: Decimal,
) -> Decimal | None:
    for item in rates.registry_drills:
        if (
            not item.blocked_reason
            and item.resource_unit == "holes"
            and item.drill_type == drill_type
            and item.drill_diameter_mm == drill.diameter_mm
            and item.max_drill_depth_mm is not None
            and 0 < drill.depth_mm <= item.max_drill_depth_mm
        ):
            return drill.count * item_usage_rate(
                registry_item_for_ledger(item), registry_cost_factors(item, wear)
            )
    basket = _drill_basket_for(drill.diameter_mm, drill_type, rates.drill_baskets)
    return _tool_charge(minutes, basket, wear) if basket is not None else None


def _material_bases(
    request: CalculateRequestDTO, gross_volume: float, net_volume: float
) -> tuple[Decimal, Decimal, Decimal]:
    density = request.material.density_g_cm3
    gross = _decimal(gross_volume) * density / 1_000_000
    net = _decimal(net_volume) * density / 1_000_000
    scrap_rate = request.material.scrap_price_per_kg * NORMS.scrap_recovery_fraction
    return gross, net, scrap_rate


def _cooperation_qty(
    unit: str,
    m_net_kg: float,
    area_dm2: float,
    override: Decimal | None,
) -> Decimal:
    """Количество услуги на деталь: KG — по массе, DM2 — по площади,
    PIECE — штука, METER — только явное количество (длину реза 2.5D-модель
    не знает)."""
    if override is not None:
        return override
    if unit == "KG":
        return Decimal(str(round(m_net_kg, 3)))
    if unit == "DM2":
        return Decimal(str(round(area_dm2, 3)))
    if unit == "PIECE":
        return Decimal("1")
    if unit == "METER":
        raise ValueError(
            "Для услуги с тарификацией за пог. м укажите количество вручную"
        )
    return Decimal("0")


class FeatureCostingEngine:
    """Чистое ядро Контура 1 (объёмно-поверхностный метод).

    To = Vrem / (Q * Kq) + Asurf_outer / (S_main * Ks) * KIT
         + Asurf_inner / (S_inner * Ks) * KIT + Σ Tсверления
    Tшт = To * (1 + alpha)                          alpha ≈ 8%
    Cmat = Mgross * Pmat - (Mgross - Mnet) * Kсбора * Pscrap
    Ccoop = Σ qty_i(unit, MOQ/batch) * price_i      (термо за кг, гальв за дм²…)
    Price = (Cmat + Ccoop + ΣСтанок + Ctool + Cспец/N)
            * (1 + margin_percent * Kmargin(Ugroup) / 100)   APS-динамика
    Floor = Cmat + Ccoop + ΣTo_i·R_i + труд + Ctool   переменные издержки:
            без α, Tпз и спец-оснастки — ниже цены не бывает (антидемпинг)
    """

    @staticmethod
    def calculate(
        request: CalculateRequestDTO,
        rates: MasterDataRates,
        geometry_override: geometry.GeometryMetrics | None = None,
    ) -> CalculationResultDTO:
        # SCAD-режим: готовые метрики из STL-сетки вместо аналитики шаблона
        geo = (
            geometry_override
            if geometry_override is not None
            else geometry.net_metrics(request)
        )
        geometry.validate_physical_geometry(
            geo.v_net_mm3, geo.v_gross_mm3, geo.a_surf_mm2
        )
        v_removed = max(0.0, geo.v_gross_mm3 - geo.v_net_mm3)
        kq = float(request.material.k_mach_rough)
        ks = float(request.material.k_mach_finish)
        density = float(request.material.density_g_cm3)
        alpha = NORMS.auxiliary_time_multiplier

        drill_volume = sum(
            feature.count * math.pi / 4.0 * feature.diameter**2 * feature.depth
            for feature in request.features
            if isinstance(feature, HoleArrayFeature)
        )
        saw_rate = next((zone for zone in rates.zones if zone.code == "SAW_CUT"), None)
        saw_stock = geo.round_stock if saw_rate else None
        saw_volume = saw_stock.volume_mm3(saw_stock.saw_kerf_mm) if saw_stock else 0.0
        rough_volume = max(0.0, v_removed - drill_volume - saw_volume)
        t_rough = rough_volume / 1000.0 / (rates.main.q_rough_cm3_min * kq)
        t_finish_outer = (
            (geo.a_outer_mm2 / 10000.0)
            / (rates.main.s_finish_dm2_min * ks)
            * rates.kit_multiplier
        )
        s_inner = (
            rates.inner.s_finish_dm2_min
            if rates.inner is not None
            else rates.main.s_finish_dm2_min
        )
        t_finish_inner = (
            (geo.a_inner_mm2 / 10000.0) / (s_inner * ks) * rates.kit_multiplier
        )
        # Этап 2: Ra <= 1.6 — повышающий коэффициент чистового прохода
        k_finish = finish_pass_multiplier(
            request.surface_roughness_ra, rates.finish_ra_multiplier
        )
        t_finish_outer *= k_finish
        t_finish_inner *= k_finish

        t_drill = 0.0
        drill_times: list[CalculationTimeLineDTO] = []
        tool_drill_cost = ZERO
        warnings: list[str] = []
        missing_normatives = list(rates.missing_normatives)
        kwear = request.material.tool_wear
        for feature in request.features:
            if isinstance(feature, HoleArrayFeature):
                feed = _drill_feed(
                    feature.diameter, feature.drill_type, rates.drilling_bands
                )
                if feed is None or feed <= 0:
                    missing_normatives.append(
                        f"Сверление Ø{feature.diameter} мм вне диапазонов подач "
                        f"({rates.drilling_bands[0].diameter_from_mm}–"
                        f"{rates.drilling_bands[-1].diameter_to_mm} мм) — "
                        "время НЕ начислено; добавьте диапазон в /rates/drilling-rates"
                        if rates.drilling_bands
                        else "Справочник подач сверления пуст — время сверления "
                        "не начисляется"
                    )
                    continue
                depth = geometry.drilling_depth_mm(feature)
                # Этап 2: глубокое сверление — вывод сверла (peck drilling)
                k_deep, deep_risk = peck_drilling_factor(depth, feature.diameter)
                feature_time = feature.count * depth / (feed * kq) * k_deep
                if deep_risk is not None:
                    warnings.append(f"Ø{feature.diameter} мм: {deep_risk}")
                t_drill += feature_time
                drill_times.append(
                    _time(
                        f"Сверление {feature.count} × Ø{feature.diameter:g}",
                        feature_time,
                        feature.count * depth,
                        "мм",
                        feed * kq / k_deep,
                    )
                )
                charge = _drill_tool_charge(
                    RouteDrilling(feature.diameter, feature.depth, feature.count),
                    feature.drill_type, feature_time, rates, kwear,
                )
                if charge is None:
                    missing_normatives.append(
                        f"Для сверления Ø{feature.diameter} мм нет "
                        "инструментальной корзины — стоимость инструмента "
                        "не начислена (/rates/tools)"
                    )
                else:
                    tool_drill_cost += charge

        kits = dict(rates.tool_kits)
        tool_main_cost = _operation_tool_cost(
            rates.main.code, t_rough + t_finish_outer, kwear, kits,
            rates.main_basket, missing_normatives,
            extra_required_minutes=t_finish_inner if rates.inner is None else 0.0,
        )
        tool_inner_cost = (
            _operation_tool_cost(
                rates.inner.code, t_finish_inner, kwear, kits,
                rates.inner_basket, missing_normatives,
            )
            if rates.inner is not None else ZERO
        )
        tool_cost = tool_main_cost + tool_inner_cost + tool_drill_cost

        main_time = (t_rough + t_finish_outer + t_drill) * alpha
        if rates.inner is None:
            main_time += t_finish_inner * alpha
            inner_time = 0.0
        else:
            inner_time = t_finish_inner * alpha
        machine_time = main_time + inner_time
        # Этап 2: установы — ПЗВ главного станка × число установов
        # (T1 с двух торцов, фрезерные элементы на телах вращения)
        setup_count = template_setup_count(request)
        aux_setup_per_unit = (setup_count - 1) * NORMS.reinstallation_min_per_part
        main_setup_total = rates.main.setup_time_min * setup_count
        setup_total = main_setup_total + (
            rates.inner.setup_time_min if rates.inner is not None else 0.0
        )

        m_net = geo.v_net_mm3 * density / 1_000_000.0
        m_gross = geo.v_gross_mm3 * density / 1_000_000.0
        kim = round(m_net / m_gross, 3) if m_gross > 0 else None
        gross, net, scrap_rate = _material_bases(
            request, geo.v_gross_mm3, geo.v_net_mm3
        )
        material_cost = (
            gross * request.material.cost_per_kg - (gross - net) * scrap_rate
        )

        batch = request.batch_size
        saw_operation = None
        saw_floor = ZERO
        if saw_rate is not None and saw_stock is not None and saw_volume > 0:
            area_dm2 = math.pi * (saw_stock.diameter_mm / 2) ** 2 / 10_000
            saw_feed = saw_rate.s_finish_dm2_min * kq
            cutting = area_dm2 / saw_feed
            saw_minutes = cutting * alpha
            saw_machine_rate = saw_rate.machine_rate_per_min
            saw_setup_cost = _decimal(saw_rate.setup_time_min) * saw_machine_rate
            saw_cost = _decimal(saw_minutes) * saw_machine_rate + saw_setup_cost / batch
            saw_tools = _operation_tool_cost(
                saw_rate.code, cutting, kwear, kits, saw_rate.basket, missing_normatives
            )
            saw_operation = _priced_operation(
                saw_rate.code, saw_rate.name, saw_machine_rate,
                minutes=saw_minutes, setup=saw_rate.setup_time_min, cost=saw_cost,
                batch=batch, tools=saw_tools,
                tool_source=_kit_source(kits.get(saw_rate.code, ())),
                times=(
                    _time(
                        "Рез по сечению заготовки", cutting, area_dm2, "дм²", saw_feed
                    ),
                ),
            )
            machine_time += saw_minutes
            setup_total += saw_rate.setup_time_min
            tool_cost += saw_tools
            saw_floor = _decimal(cutting) * saw_machine_rate
        main_rate = rates.main.machine_rate_per_min
        main_cost = (
            _decimal(main_time) + _decimal(aux_setup_per_unit)
        ) * main_rate + _decimal(main_setup_total) * main_rate / batch
        setup_cost_total = _decimal(main_setup_total) * main_rate + (
            _decimal(rates.inner.setup_time_min) * rates.inner.machine_rate_per_min
            if rates.inner is not None
            else ZERO
        )
        if rates.inner is not None:
            inner_rate = rates.inner.machine_rate_per_min
            inner_cost = (
                _decimal(inner_time) * inner_rate
                + _decimal(rates.inner.setup_time_min) * inner_rate / batch
            )
        else:
            inner_cost = ZERO
        aux_cost = sum(
            (
                _decimal(aux.fixed_time_min) * aux.rate_per_min
                for aux in rates.auxiliary
            ),
            ZERO,
        )
        machine_cost = main_cost + inner_cost + aux_cost
        if saw_operation is not None:
            machine_cost += saw_cost
            setup_cost_total += saw_setup_cost
        special_tool_per_part = request.special_tool_cost / batch

        # Кооперация (Ccoop): qty на деталь по единице тарификации,
        # MOQ амортизируется на партию (min_lot / batch на деталь).
        coop_by_id = {rate.service_id: rate for rate in rates.cooperation}
        cooperation_lines: list[CooperationBreakdownDTO] = []
        cooperation_cost = ZERO
        area_dm2 = (geo.a_outer_mm2 + geo.a_inner_mm2) / 10000.0
        for line in request.cooperation:
            rate = coop_by_id.get(line.service_id)
            if rate is None:
                continue
            qty = _cooperation_qty(rate.unit, m_net, area_dm2, line.qty_override)
            qty_effective = max(qty, rate.min_lot_qty / batch)
            line_cost = qty_effective * rate.price_per_unit
            cooperation_cost += line_cost
            cooperation_lines.append(
                CooperationBreakdownDTO(
                    name=rate.name,
                    unit=rate.unit,
                    qty=qty_effective.quantize(Decimal("0.001")),
                    unit_price=rate.price_per_unit,
                    cost=_money(line_cost),
                )
            )

        # Floor Price (docx, защита от демпинга): переменные издержки —
        # только основное машинное время To (без α и Tпз), материал,
        # кооперация, труд aux; tool_cost уже содержит ×1.05.
        inner_floor_rate = (
            rates.inner.machine_rate_per_min if rates.inner is not None else main_rate
        )
        floor_price = (
            material_cost
            + cooperation_cost
            + _decimal(t_rough + t_finish_outer + t_drill) * main_rate
            + _decimal(t_finish_inner) * inner_floor_rate
            + aux_cost
            + tool_cost
            + saw_floor
        )

        production_cost = (
            material_cost
            + machine_cost
            + tool_cost
            + special_tool_per_part
            + cooperation_cost
        )
        margin = request.margin_percent * _decimal(rates.margin_multiplier) / 100
        price_per_part = production_cost * (1 + margin)

        rough = _time(
            "Черновая обработка",
            t_rough,
            rough_volume / 1000,
            "см³",
            rates.main.q_rough_cm3_min * kq,
        )
        outer = _time(
            "Чистовая обработка наружных поверхностей",
            t_finish_outer,
            geo.a_outer_mm2 / 10000,
            "дм²",
        )
        inner = _time(
            "Чистовая обработка внутренних поверхностей",
            t_finish_inner,
            geo.a_inner_mm2 / 10000,
            "дм²",
        )

        # Этап 2: разделение фаз — стружка > 40% (КИМ < 0.60) или перепад
        # ступеней > 30 мм → «черновая: обдирка» + «чистовая: доводка»
        if _phase_split_needed(request, kim):
            rough_time = (t_rough + t_drill) * alpha
            finish_time = (
                t_finish_outer + (t_finish_inner if rates.inner is None else 0)
            ) * alpha
            base_time = t_rough + t_finish_outer
            rough_tool_share = (
                _decimal(t_rough / base_time) if base_time > 0 else Decimal(1)
            )
            rough_cost = (
                _decimal(rough_time) + _decimal(aux_setup_per_unit)
            ) * main_rate + _decimal(main_setup_total) * main_rate / batch
            operations = [
                _priced_operation(
                    rates.main.code,
                    f"{rates.main.name} (черновая: обдирка)",
                    rates.main.machine_rate_per_min,
                    minutes=rough_time,
                    setup=main_setup_total,
                    batch=batch,
                    reinstallation=aux_setup_per_unit,
                    cost=rough_cost,
                    tools=tool_main_cost * rough_tool_share + tool_drill_cost,
                    tool_source=_kit_source(kits.get(rates.main.code, ())),
                    times=(rough, *drill_times),
                    phase="rough",
                ),
                _priced_operation(
                    rates.main.code,
                    f"{rates.main.name} (чистовая: доводка)",
                    rates.main.machine_rate_per_min,
                    minutes=finish_time,
                    batch=batch,
                    cost=_decimal(finish_time) * main_rate,
                    tools=tool_main_cost * (1 - rough_tool_share),
                    tool_source=_kit_source(kits.get(rates.main.code, ())),
                    times=(outer, *((inner,) if rates.inner is None else ())),
                    phase="finish",
                ),
            ]
        else:
            operations = [
                _priced_operation(
                    rates.main.code,
                    rates.main.name,
                    rates.main.machine_rate_per_min,
                    minutes=main_time,
                    setup=main_setup_total,
                    batch=batch,
                    reinstallation=aux_setup_per_unit,
                    cost=main_cost,
                    tools=tool_main_cost + tool_drill_cost,
                    tool_source=_kit_source(kits.get(rates.main.code, ())),
                    phase="main",
                    times=(
                        rough,
                        outer,
                        *drill_times,
                        *((inner,) if rates.inner is None else ()),
                    ),
                )
            ]
        if rates.inner is not None:
            operations.append(
                _priced_operation(
                    rates.inner.code,
                    rates.inner.name,
                    rates.inner.machine_rate_per_min,
                    minutes=inner_time,
                    setup=rates.inner.setup_time_min,
                    batch=batch,
                    cost=inner_cost,
                    tools=tool_inner_cost,
                    tool_source=_kit_source(kits.get(rates.inner.code, ())),
                    times=(inner,),
                    phase="inner",
                )
            )
        if saw_operation is not None:
            operations.insert(0, saw_operation)
        for aux in rates.auxiliary:
            operations.append(
                _priced_operation(
                    aux.code,
                    aux.name,
                    aux.rate_per_min,
                    minutes=aux.fixed_time_min,
                    batch=batch,
                    cost=_decimal(aux.fixed_time_min) * aux.rate_per_min,
                    auxiliary_source=aux.code,
                )
            )

        mass = machining_mass_balance(
            geo.v_net_mm3, geo.v_gross_mm3, density, geo.round_stock
        )
        return CalculationResultDTO(
            v_net_cm3=round(geo.v_net_mm3 / 1000.0, 3),
            v_gross_cm3=round(geo.v_gross_mm3 / 1000.0, 3),
            v_removed_cm3=round(v_removed / 1000.0, 3),
            m_net_kg=round(m_net, 3),
            m_gross_kg=round(m_gross, 3),
            material_cost=_money(material_cost),
            material_charges=_material_charges(
                request, gross, net, scrap_rate, material_cost
            ),
            production_cost_per_part=_money(production_cost),
            production_cost_batch=_money(production_cost * batch),
            machine_time_min=round(machine_time, 3),
            setup_time_min=setup_total,
            price_per_part=_money(price_per_part),
            batch_total_price=_money(price_per_part * batch),
            tool_cost=_money(tool_cost),
            cooperation_cost=_money(cooperation_cost),
            operations=operations,
            cooperations=cooperation_lines,
            margin_multiplier=rates.margin_multiplier,
            capacity_utilization_percent=rates.capacity_utilization_percent,
            bottleneck_group=rates.bottleneck_group,
            floor_price_per_part=_money(floor_price),
            standard_stock_diameter_mm=geo.stock_diameter_mm,
            blank_length_mm=geo.blank_length_mm,
            blank_weight_kg=round(m_gross, 3),
            net_weight_kg=round(m_net, 3),
            chip_weight_kg=round(mass.chips_kg, 6),
            mass_balance=mass,
            kim=kim,
            # --- Этап 2: трудоёмкость по установам и ПЗВ ---
            machine_time_per_unit_min=round(machine_time, 3),
            setup_time_total_min=setup_total,
            setup_cost_share_per_unit=_money(setup_cost_total / batch),
            aux_setup_time_per_unit_min=aux_setup_per_unit,
            setup_count=setup_count,
            warnings=list(dict.fromkeys([*missing_normatives, *warnings])),
            missing_normatives=list(dict.fromkeys(missing_normatives)),
        )

    # ------------------------------------------------------------------
    # MODEL-режим (Фаза M2): Delta-конвейер 3-х стадий.
    # Существующий calculate() выше не меняется ни на строку — золотые
    # числа TEMPLATE-режима (66+ тестов) остаются побитово прежними.
    # ------------------------------------------------------------------

    @staticmethod
    def calculate_model(
        request: CalculateRequestDTO,
        rates: MasterDataRates,
        inputs: ModelCostingInputs,
    ) -> CalculationResultDTO:
        """Тот же объёмно-поверхностный метод, но геометрия — из сеток стадий.

        To = Vrem_base/(Q·Kq) + Aouter/(S·Ks)·KIT + Σ Tфич(дельты intersection)
        REWORK_ONLY: базовое формообразование не тарифицируется (деталь
        заказчика), материал = 0 — считаются только фичи и установка.
        Установы: Tпз_main × N_направлений; 4/5-я ось — множитель SETUP_5AXIS.
        """
        rework = request.blank_strategy == "REWORK_ONLY"
        v_net = inputs.v_final_mm3
        v_gross = inputs.v_base_mm3 if rework else inputs.stock.v_gross_mm3
        geometry.validate_physical_geometry(v_net, v_gross, inputs.a_final_mm2)
        v_features = sum(cut.v_cut_mm3 for cut in inputs.cuts.values())
        # Профильные зоны (зубья/контур): объём (если заявлен) — реальная
        # стружка, время считается по операции зоны
        zone_features = tuple(
            f for f in request.features if isinstance(f, ProfileZoneDTO)
        )
        v_zones = sum(
            zone.volume_cm3 * 1000.0
            for zone in zone_features
            if zone.volume_cm3 is not None
        )
        v_removed = max(0.0, v_gross - v_net)
        allocated = inputs.stock.v_removed_base_mm3 + v_features + v_zones

        tagged_bore_area = sum(
            feature.manual_area_dm2 * 10000.0
            for feature in request.features
            if isinstance(feature, SurfaceTagDTO) and feature.surface_kind == "BORE"
        )
        tagged_outer_area = sum(
            feature.manual_area_dm2 * 10000.0
            for feature in request.features
            if isinstance(feature, SurfaceTagDTO) and feature.surface_kind != "BORE"
        )
        bore_cut_area = 0.0
        milling_cut_area = 0.0
        for feature in request.features:
            if (
                not isinstance(feature, CsgFeatureDTO)
                or feature.feature_id not in inputs.cuts
            ):
                continue
            if feature.process_type == "BORE_H7":
                bore_cut_area += inputs.cuts[feature.feature_id].a_cut_mm2
            elif feature.process_type != "DRILL_HOLE":
                milling_cut_area += inputs.cuts[feature.feature_id].a_cut_mm2
        a_inner = max(0.0, inputs.a_inner_mm2 - bore_cut_area - tagged_bore_area)
        # Площадь зон тарифицируется их собственной операцией — из наружной
        # чистовой исключается, чтобы не считать дважды
        a_zones = sum(zone.area_dm2 * 10000.0 for zone in zone_features) + math.fsum(
            zone.area_mm2 for zone in inputs.route_zones
        )
        assigned_area = inputs.a_inner_mm2 + a_zones + milling_cut_area
        a_outer = max(0.0, inputs.a_final_mm2 - assigned_area)

        kq = float(request.material.k_mach_rough)
        ks = float(request.material.k_mach_finish)
        density = float(request.material.density_g_cm3)
        alpha = NORMS.auxiliary_time_multiplier
        kwear = request.material.tool_wear

        # Стадия S0→S1: базовое формообразование (0 при REWORK — деталь готова)
        base_removed = max(
            inputs.stock.v_removed_base_mm3
            - math.fsum(zone.volume_mm3 for zone in inputs.route_zones)
            - inputs.unallocated_volume_mm3,
            0.0,
        )
        t_rough_base = base_removed / 1000.0 / (rates.main.q_rough_cm3_min * kq)
        # REWORK: наружную поверхность заказчика не обрабатываем — только фичи;
        # внутренняя площадь в MODEL-режиме всегда фичевая (вырезы/теги) — её
        # чистовой проход остаётся.
        t_finish_outer = (
            0.0
            if rework
            else (a_outer / 10000.0)
            / (rates.main.s_finish_dm2_min * ks)
            * rates.kit_multiplier
        )
        s_inner = (
            rates.inner.s_finish_dm2_min
            if rates.inner is not None
            else rates.main.s_finish_dm2_min
        )
        t_finish_inner = (a_inner / 10000.0) / (s_inner * ks) * rates.kit_multiplier
        # Этап 2: Ra <= 1.6 — повышающий коэффициент чистовых проходов
        k_finish = finish_pass_multiplier(
            request.surface_roughness_ra, rates.finish_ra_multiplier
        )
        if not rework:
            t_finish_outer *= k_finish
        t_finish_inner *= k_finish

        # Стадия S1→S2: фичи-модификаторы по точным дельтам intersection()
        t_features_main = 0.0
        t_features_inner = 0.0
        main_feature_times: list[CalculationTimeLineDTO] = []
        inner_feature_times: list[CalculationTimeLineDTO] = []
        tool_drill_cost = ZERO
        warnings: list[str] = []
        missing_normatives = list(rates.missing_normatives)
        if not math.isclose(allocated, v_removed, rel_tol=0.005, abs_tol=0.01):
            missing_normatives.append(
                "Заявленный съём по элементам и зонам не сходится "
                "с балансом исходной и готовой детали."
            )
        if max(assigned_area, tagged_outer_area) > inputs.a_final_mm2 + 0.01:
            missing_normatives.append(
                "Площадь отмеченных зон превышает площадь готовой детали."
            )
        if bore_cut_area and tagged_bore_area:
            missing_normatives.append(
                "Уточните, относится ли ручная метка расточки к уже учтённому вырезу."
            )
        if rework and not (
            v_features or tagged_bore_area or tagged_outer_area or a_zones
        ):
            missing_normatives.append(
                "Укажите обработку для доработки детали заказчика."
            )
        for feature in request.features:
            if isinstance(feature, SurfaceTagDTO):
                # Тег: чистовой проход с KIT по указанной площади
                area = feature.manual_area_dm2 * 10000.0
                finish = (
                    (area / 10000.0) / (s_inner * ks) * rates.kit_multiplier * k_finish
                )
                time_line = _time(
                    "Чистовая обработка по требованиям", finish, area / 10000, "дм²"
                )
                if feature.surface_kind == "BORE" and rates.inner is not None:
                    t_features_inner += finish
                    inner_feature_times.append(time_line)
                else:
                    t_features_main += finish
                    main_feature_times.append(time_line)
                continue
            if not isinstance(feature, CsgFeatureDTO):
                continue  # HOLE_ARRAY/RECT_POCKET в MODEL-режиме не приходят
            cut = inputs.cuts.get(
                feature.feature_id, FeatureCut(v_cut_mm3=0.0, a_cut_mm2=0.0)
            )
            if cut.v_cut_mm3 <= 0.0:
                warnings.append(
                    f"Элемент {feature.feature_id} не снимает материал. "
                    "Время выреза равно нулю."
                )
                continue
            if feature.process_type == "DRILL_HOLE":
                feed = _drill_feed(
                    feature.tool_diameter_mm, feature.drill_type, rates.drilling_bands
                )
                if feed is None or feed <= 0:
                    missing_normatives.append(
                        f"Сверление Ø{feature.tool_diameter_mm} мм вне диапазонов "
                        "подач — время НЕ начислено; добавьте диапазон в "
                        "/rates/drilling-rates"
                        if rates.drilling_bands
                        else "Справочник подач сверления пуст — время сверления "
                        "не начисляется"
                    )
                    continue
                # Эффективная глубина из ТОЧНОГО объёма выреза: работает и при
                # входе сверла в наклонную/сферическую стенку
                section = math.pi / 4.0 * feature.tool_diameter_mm**2
                total_section = section * feature.pattern_count
                depth_eff = cut.v_cut_mm3 / total_section if total_section > 0 else 0.0
                depth_total = depth_eff + NORMS.drill_approach_mm
                # Этап 2: глубокое сверление — вывод сверла (peck drilling)
                k_deep, deep_risk = peck_drilling_factor(
                    depth_total, feature.tool_diameter_mm
                )
                feature_time = (
                    feature.pattern_count * depth_total / (feed * kq) * k_deep
                )
                if deep_risk is not None:
                    warnings.append(f"Ø{feature.tool_diameter_mm} мм: {deep_risk}")
                t_features_main += feature_time
                main_feature_times.append(
                    _time(
                        f"Сверление {feature.pattern_count} "
                        f"× Ø{feature.tool_diameter_mm:g}",
                        feature_time,
                        feature.pattern_count * depth_total,
                        "мм",
                        feed * kq / k_deep,
                    )
                )
                charge = _drill_tool_charge(
                    RouteDrilling(
                        feature.tool_diameter_mm,
                        cylinder_height_mm(feature.primitive) or 0,
                        feature.pattern_count,
                    ),
                    feature.drill_type, feature_time, rates, kwear,
                )
                if charge is None:
                    missing_normatives.append(
                        f"Для сверления Ø{feature.tool_diameter_mm} мм нет "
                        "инструментальной корзины — стоимость инструмента "
                        "не начислена (/rates/tools)"
                    )
                else:
                    tool_drill_cost += charge
            elif feature.process_type == "BORE_H7":
                q_bore = (
                    rates.inner.q_rough_cm3_min
                    if rates.inner is not None
                    else rates.main.q_rough_cm3_min
                )
                rough_bore = cut.v_cut_mm3 / 1000.0 / (q_bore * kq)
                finish_bore = (
                    (cut.a_cut_mm2 / 10000.0) / (s_inner * ks) * rates.kit_multiplier
                )
                t_features_inner += rough_bore + finish_bore
                inner_feature_times.extend(
                    (
                        _time(
                            "Растачивание",
                            rough_bore,
                            cut.v_cut_mm3 / 1000,
                            "см³",
                            q_bore * kq,
                        ),
                        _time(
                            "Чистовая обработка расточки",
                            finish_bore,
                            cut.a_cut_mm2 / 10000,
                            "дм²",
                        ),
                    )
                )
            else:  # MILL_POCKET / MILL_SLOT / MILL_FACE — ставки главной операции
                rough_feature = (
                    cut.v_cut_mm3 / 1000.0 / (rates.main.q_rough_cm3_min * kq)
                )
                finish_feature = (
                    (cut.a_cut_mm2 / 10000.0)
                    / (rates.main.s_finish_dm2_min * ks)
                    * rates.kit_multiplier
                )
                t_features_main += rough_feature + finish_feature
                main_feature_times.extend(
                    (
                        _time(
                            "Выборка материала",
                            rough_feature,
                            cut.v_cut_mm3 / 1000,
                            "см³",
                        ),
                        _time(
                            "Чистовая обработка элемента",
                            finish_feature,
                            cut.a_cut_mm2 / 10000,
                            "дм²",
                        ),
                    )
                )

        # Профильные зоны (зубья/шлицы/контур): время и стоимость по своей
        # операции из справочника; наладка — один Tпз на уникальный код
        zone_rate_by_code = {rate.code: rate for rate in rates.zones}
        zone_time_by_code: dict[str, float] = {}
        zone_time_lines: dict[str, list[CalculationTimeLineDTO]] = {}
        zone_setups: dict[str, float] = {}
        zone_tools: dict[str, Decimal] = {}
        pending_zones: dict[str, str] = {}
        zone_titles: dict[str, str] = {}
        zone_steps: dict[str, list[str]] = {}
        drilling_codes: set[str] = set()
        kits = dict(rates.tool_kits)
        for zone in zone_features:
            rate = zone_rate_by_code.get(zone.operation_code)
            if rate is None:
                missing_normatives.append(
                    "Укажите нормы производительности и ставку "
                    f"{zone.operation_code} в НСИ."
                )
                continue
            t_zone = (
                (zone.area_dm2) / (rate.s_finish_dm2_min * ks) * rates.kit_multiplier
            )
            terms = zone_time_lines.setdefault(rate.code, [])
            terms.append(_time("Чистовая обработка зоны", t_zone, zone.area_dm2, "дм²"))
            if zone.volume_cm3 is not None:
                rough_zone = zone.volume_cm3 / (rate.q_rough_cm3_min * kq)
                t_zone += rough_zone
                terms.append(_time("Съём в зоне", rough_zone, zone.volume_cm3, "см³"))
            zone_time_by_code[rate.code] = (
                zone_time_by_code.get(rate.code, 0.0) + t_zone
            )
            zone_setups[rate.code] = rate.setup_time_min
            if rate.basket is None:
                pending_zones[rate.code] = (
                    f"Укажите инструментальную корзину {rate.code} в НСИ."
                )
                missing_normatives.append(pending_zones[rate.code])
            else:
                zone_tools[rate.code] = zone_tools.get(rate.code, ZERO) + _tool_charge(
                    t_zone, rate.basket, kwear
                )
        for route_zone in inputs.route_zones:
            code = route_zone.code
            zone_titles[code] = route_zone.name
            zone_steps.setdefault(code, []).extend(route_zone.step_ids)
            rate = zone_rate_by_code.get(code)
            reason = route_zone.pending_reason
            if rate is None and reason is None:
                reason = f"Укажите нормы производительности и ставку {code} в НСИ."
            if reason is not None:
                pending_zones[code] = reason
                missing_normatives.append(f"{route_zone.name}. {reason}")
                continue
            assert rate is not None
            if route_zone.drills:
                if route_zone.shares_setup:
                    drilling_codes.add(code)
                minutes, tool, terms, missing, risks = _route_drilling(
                    route_zone.drills, rates, kq, kwear, rate.drill_kits, rate.basket
                )
                if minutes:
                    zone_time_by_code[code] = minutes
                    zone_time_lines[code] = terms
                    zone_setups[code] = (
                        0.0
                        if route_zone.shares_setup
                        else rate.setup_time_min * route_zone.setups
                    )
                    zone_tools[code] = tool
                if missing:
                    pending_zones[code] = " ".join(dict.fromkeys(missing))
                    missing_normatives.extend(missing)
                warnings.extend(risks)
                continue
            time_lines: tuple[CalculationTimeLineDTO, ...]
            if (
                route_zone.norm_time_min is not None
                and route_zone.norm_time_source is not None
            ):
                t_zone = route_zone.norm_time_min
                time_lines = (
                    CalculationTimeLineDTO(
                        title=route_zone.norm_basis or route_zone.name,
                        minutes=t_zone,
                        time_source=route_zone.norm_time_source,
                        phase="cutting",
                    ),
                )
            elif route_zone.norm_time_min is not None:
                # Норма маршрута (зубофрезерование по модулю, зубьям и ширине
                # венца): съём по Q/S не считается, kq поправляет на материал.
                t_zone = route_zone.norm_time_min / kq
                time_lines = (
                    _time(
                        route_zone.norm_basis or "Обработка по норме маршрута",
                        t_zone,
                        t_zone,
                        "мин",
                    ),
                )
            elif route_zone.surface_norm:
                # Электроэрозионная вырезка: время даёт производительность по
                # площади сечения реза (S операции), снятый объём не считается.
                area_dm2 = route_zone.area_mm2 / 10000.0
                wire_feed = rate.s_finish_dm2_min * ks
                t_zone = area_dm2 / wire_feed * rates.kit_multiplier * k_finish
                time_lines = (
                    _time("Вырезание по площади", t_zone, area_dm2, "дм²", wire_feed),
                )
            elif route_zone.saw_area_mm2 is not None:
                section = route_zone.saw_area_mm2 / 10000.0
                feed = rate.s_finish_dm2_min * kq
                t_zone = section / feed
                time_lines = (
                    _time("Рез по сечению заготовки", t_zone, section, "дм²", feed),
                )
            else:
                rough_zone = (
                    route_zone.volume_mm3 / 1000.0 / (rate.q_rough_cm3_min * kq)
                )
                finish_zone = (
                    route_zone.area_mm2
                    / 10000.0
                    / (rate.s_finish_dm2_min * ks)
                    * rates.kit_multiplier
                    * k_finish
                )
                t_zone = rough_zone + finish_zone
                time_lines = (
                    _time(
                        "Съём в зоне", rough_zone, route_zone.volume_mm3 / 1000, "см³"
                    ),
                    _time(
                        "Чистовая обработка зоны",
                        finish_zone,
                        route_zone.area_mm2 / 10000,
                        "дм²",
                    ),
                )
            zone_time_lines.setdefault(code, []).extend(time_lines)
            zone_time_by_code[code] = zone_time_by_code.get(code, 0.0) + t_zone
            zone_setups[code] = rate.setup_time_min * route_zone.setups
            if kit := kits.get(code):
                zone_tools[code] = _kit_charge(kit, t_zone, kwear)
            elif rate.step_kits:
                tool_cost = ZERO
                for (volume, area), step_kit in zip(
                    route_zone.step_amounts, rate.step_kits, strict=True
                ):
                    if route_zone.norm_time_min is not None or route_zone.surface_norm:
                        # Норма задана зоне целиком: делится по снятому объёму.
                        share = (
                            volume / route_zone.volume_mm3
                            if route_zone.volume_mm3 > 0
                            else 1 / len(rate.step_kits)
                        )
                        cutting = t_zone * share
                    else:
                        cutting = volume / 1000 / (rate.q_rough_cm3_min * kq) + (
                            area / 10_000 / (rate.s_finish_dm2_min * ks)
                            * rates.kit_multiplier * k_finish
                        )
                    if step_kit:
                        tool_cost += _kit_charge(step_kit, cutting, kwear)
                    elif rate.basket is not None:
                        tool_cost += _tool_charge(cutting, rate.basket, kwear)
                    elif cutting > 0 and code not in pending_zones:
                        reason = f"Укажите инструментальную корзину {code} в НСИ."
                        pending_zones[code] = reason
                        missing_normatives.append(f"{route_zone.name}. {reason}")
                zone_tools[code] = tool_cost
            elif rate.basket is None:
                reason = f"Укажите инструментальную корзину {code} в НСИ."
                pending_zones[code] = reason
                missing_normatives.append(f"{route_zone.name}. {reason}")
            else:
                zone_tools[code] = _tool_charge(t_zone, rate.basket, kwear)
        zone_machine_time = sum(zone_time_by_code.values()) * alpha
        zone_setups_total = sum(zone_setups.values())

        tool_main_cost = _operation_tool_cost(
            rates.main.code, t_rough_base + t_finish_outer + t_features_main, kwear,
            kits, rates.main_basket, missing_normatives,
            extra_required_minutes=(
                t_finish_inner + t_features_inner if rates.inner is None else 0.0
            ),
        )
        tool_inner_cost = (
            _operation_tool_cost(
                rates.inner.code, t_finish_inner + t_features_inner, kwear, kits,
                rates.inner_basket, missing_normatives,
            )
            if rates.inner is not None else ZERO
        )
        tool_cost = (
            tool_main_cost
            + tool_inner_cost
            + tool_drill_cost
            + sum(zone_tools.values())
        )

        main_time = (t_rough_base + t_finish_outer + t_features_main) * alpha
        if rates.inner is None:
            main_time += (t_finish_inner + t_features_inner) * alpha
            inner_time = 0.0
        else:
            inner_time = (t_finish_inner + t_features_inner) * alpha
        machine_time = main_time + inner_time + zone_machine_time

        # Установы: число направлений подхода × Tпз; 5-я ось — множитель БД
        k5 = rates.setup_5axis_multiplier if inputs.requires_5axis else 1.0
        main_setup_total = rates.main.setup_time_min * inputs.setups * k5
        setup_total = (
            main_setup_total
            + (rates.inner.setup_time_min if rates.inner is not None else 0.0)
            + zone_setups_total
        )
        # Этап 2: полная стоимость наладки на партию (для доли в 1 детали)
        setup_cost_total = (
            _decimal(main_setup_total) * rates.main.machine_rate_per_min
            + (
                _decimal(rates.inner.setup_time_min) * rates.inner.machine_rate_per_min
                if rates.inner is not None
                else ZERO
            )
            + sum(
                (
                    _decimal(zone_setups[zone_rate.code])
                    * zone_rate.machine_rate_per_min
                    for zone_rate in rates.zones
                    if zone_rate.code in zone_time_by_code
                ),
                ZERO,
            )
        )

        m_net = v_net * density / 1_000_000.0
        m_gross = v_gross * density / 1_000_000.0
        # КИМ не определён для доработки заготовки заказчика (материал чужой)
        kim = None if rework or m_gross <= 0 else round(m_net / m_gross, 3)
        # REWORK_ONLY: материал заказчика, стоимости заготовки нет
        gross, net, scrap_rate = _material_bases(request, v_gross, v_net)
        material_cost = (
            ZERO
            if rework
            else gross * request.material.cost_per_kg - (gross - net) * scrap_rate
        )

        batch = request.batch_size
        main_rate = rates.main.machine_rate_per_min
        # Этап 2: переустановка/привязка на каждый доп. установ, мин/шт
        aux_setup_per_unit = (inputs.setups - 1) * NORMS.reinstallation_min_per_part
        main_cost = (
            _decimal(main_time) + _decimal(aux_setup_per_unit)
        ) * main_rate + _decimal(main_setup_total) * main_rate / batch
        if rates.inner is not None:
            inner_rate = rates.inner.machine_rate_per_min
            inner_cost = (
                _decimal(inner_time) * inner_rate
                + _decimal(rates.inner.setup_time_min) * inner_rate / batch
            )
        else:
            inner_cost = ZERO
        aux_cost = sum(
            (
                _decimal(aux.fixed_time_min) * aux.rate_per_min
                for aux in rates.auxiliary
            ),
            ZERO,
        )
        zone_cost_total = ZERO
        shared_norms = {
            zone.code
            for zone in inputs.route_zones
            if zone.shares_setup and zone.norm_time_source is not None
        }
        for zone_rate in rates.zones:
            if zone_rate.code not in zone_time_by_code:
                continue
            zone_rate_value = zone_rate.machine_rate_per_min
            zone_cost_total += (
                _decimal(zone_time_by_code[zone_rate.code] * alpha) * zone_rate_value
                + _decimal(zone_setups[zone_rate.code]) * zone_rate_value / batch
            )
        machine_cost = main_cost + inner_cost + aux_cost + zone_cost_total
        special_tool_per_part = request.special_tool_cost / batch

        coop_by_id = {coop.service_id: coop for coop in rates.cooperation}
        cooperation_lines: list[CooperationBreakdownDTO] = []
        cooperation_cost = ZERO
        area_dm2 = inputs.a_final_mm2 / 10000.0
        for line in request.cooperation:
            coop_rate = coop_by_id.get(line.service_id)
            if coop_rate is None:
                continue
            qty = _cooperation_qty(coop_rate.unit, m_net, area_dm2, line.qty_override)
            qty_effective = max(qty, coop_rate.min_lot_qty / batch)
            line_cost = qty_effective * coop_rate.price_per_unit
            cooperation_cost += line_cost
            cooperation_lines.append(
                CooperationBreakdownDTO(
                    name=coop_rate.name,
                    unit=coop_rate.unit,
                    qty=qty_effective.quantize(Decimal("0.001")),
                    unit_price=coop_rate.price_per_unit,
                    cost=_money(line_cost),
                )
            )

        inner_floor_rate = (
            rates.inner.machine_rate_per_min if rates.inner is not None else main_rate
        )
        # Пол переменных: зональные времена × ставки (без наладки)
        zone_floor = sum(
            (
                _decimal(zone_time_by_code[zone_rate.code] * alpha)
                * zone_rate.machine_rate_per_min
                for zone_rate in rates.zones
                if zone_rate.code in zone_time_by_code
            ),
            ZERO,
        )
        floor_price = (
            material_cost
            + cooperation_cost
            + _decimal(t_rough_base + t_finish_outer + t_features_main) * main_rate
            + _decimal(t_finish_inner + t_features_inner) * inner_floor_rate
            + zone_floor
            + aux_cost
            + tool_cost
        )
        production_cost = (
            material_cost
            + machine_cost
            + tool_cost
            + special_tool_per_part
            + cooperation_cost
        )
        margin = request.margin_percent * _decimal(rates.margin_multiplier) / 100
        price_per_part = production_cost * (1 + margin)

        inner_terms = (
            _time(
                "Чистовая обработка внутренних поверхностей",
                t_finish_inner,
                a_inner / 10000,
                "дм²",
            ),
            *inner_feature_times,
        )
        operations = [
            _priced_operation(
                rates.main.code,
                (
                    "Базирование и фрезерование плоскостей"
                    if inputs.face_step_ids
                    else rates.main.name
                ),
                rates.main.machine_rate_per_min,
                minutes=main_time,
                setup=main_setup_total,
                batch=batch,
                reinstallation=aux_setup_per_unit,
                cost=main_cost,
                tools=tool_main_cost + tool_drill_cost,
                tool_source=_kit_source(kits.get(rates.main.code, ())),
                phase="main",
                step_ids=list(inputs.face_step_ids) or None,
                times=(
                    _time(
                        "Черновая обработка заготовки",
                        t_rough_base,
                        base_removed / 1000,
                        "см³",
                    ),
                    _time(
                        "Чистовая обработка наружных поверхностей",
                        t_finish_outer,
                        a_outer / 10000,
                        "дм²",
                    ),
                    *main_feature_times,
                    *(inner_terms if rates.inner is None else ()),
                ),
            )
        ]
        if rates.inner is not None:
            operations.append(
                _priced_operation(
                    rates.inner.code,
                    rates.inner.name,
                    rates.inner.machine_rate_per_min,
                    minutes=inner_time,
                    setup=rates.inner.setup_time_min,
                    batch=batch,
                    cost=inner_cost,
                    tools=tool_inner_cost,
                    tool_source=_kit_source(kits.get(rates.inner.code, ())),
                    times=inner_terms,
                    phase="inner",
                )
            )
        for zone_rate in rates.zones:
            if zone_rate.code not in zone_time_by_code:
                continue
            zone_rate_value = zone_rate.machine_rate_per_min
            zone_op_cost = (
                _decimal(zone_time_by_code[zone_rate.code] * alpha) * zone_rate_value
                + _decimal(zone_setups[zone_rate.code]) * zone_rate_value / batch
            )
            operations.append(
                _priced_operation(
                    zone_rate.code,
                    zone_titles.get(zone_rate.code, zone_rate.name),
                    zone_rate.machine_rate_per_min,
                    minutes=zone_time_by_code[zone_rate.code] * alpha,
                    setup=zone_setups[zone_rate.code],
                    batch=batch,
                    cost=zone_op_cost,
                    tools=zone_tools.get(zone_rate.code, ZERO),
                    tool_source=_kit_source(
                        kits.get(zone_rate.code, ()),
                        *zone_rate.drill_kits,
                        *zone_rate.step_kits,
                    ),
                    times=tuple(zone_time_lines[zone_rate.code]),
                    pending=pending_zones.get(zone_rate.code),
                    step_ids=zone_steps.get(zone_rate.code),
                    rate_source=(
                        rates.main.code
                        if zone_rate.code in drilling_codes | shared_norms
                        else None
                    ),
                )
            )
        for code, reason in pending_zones.items():
            if code not in zone_time_by_code:
                operations.append(
                    OperationBreakdownDTO(
                        code=code,
                        name=zone_titles[code],
                        machine_time_min=0,
                        setup_time_min=0,
                        machine_rate_per_min=None,
                        cost=Decimal("0.00"),
                        pending_reason=reason,
                        route_step_ids=zone_steps.get(code) or None,
                    )
                )
        for aux in rates.auxiliary:
            operations.append(
                _priced_operation(
                    aux.code,
                    aux.name,
                    aux.rate_per_min,
                    minutes=aux.fixed_time_min,
                    batch=batch,
                    cost=_decimal(aux.fixed_time_min) * aux.rate_per_min,
                    auxiliary_source=aux.code,
                )
            )

        mass = machining_mass_balance(
            v_net, v_gross, density, inputs.stock.round_stock, rework=rework
        )
        return CalculationResultDTO(
            v_net_cm3=round(v_net / 1000.0, 3),
            v_gross_cm3=round(v_gross / 1000.0, 3),
            v_removed_cm3=round(v_removed / 1000.0, 3),
            m_net_kg=round(m_net, 3),
            m_gross_kg=round(m_gross, 3),
            material_cost=_money(material_cost),
            material_charges=_material_charges(
                request, gross, net, scrap_rate, material_cost
            ),
            production_cost_per_part=_money(production_cost),
            production_cost_batch=_money(production_cost * batch),
            machine_time_min=round(machine_time, 3),
            setup_time_min=setup_total,
            price_per_part=_money(price_per_part),
            batch_total_price=_money(price_per_part * batch),
            tool_cost=_money(tool_cost),
            cooperation_cost=_money(cooperation_cost),
            operations=operations,
            cooperations=cooperation_lines,
            margin_multiplier=rates.margin_multiplier,
            capacity_utilization_percent=rates.capacity_utilization_percent,
            bottleneck_group=rates.bottleneck_group,
            floor_price_per_part=_money(floor_price),
            standard_stock_diameter_mm=inputs.stock.stock_diameter_mm,
            blank_length_mm=inputs.stock.blank_length_mm,
            blank_weight_kg=round(m_gross, 3),
            net_weight_kg=round(m_net, 3),
            chip_weight_kg=round(mass.chips_kg, 6),
            mass_balance=mass,
            kim=kim,
            # --- Этап 2: трудоёмкость по установам и ПЗВ ---
            machine_time_per_unit_min=round(machine_time, 3),
            setup_time_total_min=setup_total,
            setup_cost_share_per_unit=_money(setup_cost_total / batch),
            aux_setup_time_per_unit_min=aux_setup_per_unit,
            setup_count=inputs.setups,
            required_setups_count=inputs.setups,
            requires_5axis=inputs.requires_5axis,
            detected_morphology=inputs.morphology,
            warnings=list(dict.fromkeys([*missing_normatives, *warnings])),
            missing_normatives=list(dict.fromkeys(missing_normatives)),
        )


def machining_mass_balance(
    net_mm3: float,
    gross_mm3: float,
    density: float,
    stock: geometry.RoundStock | None,
    *,
    rework: bool = False,
) -> MachiningMassBalanceDTO:
    factor = density / 1_000_000.0
    kerf_mm3 = stock.volume_mm3(stock.saw_kerf_mm) if stock is not None else 0.0
    before_machining = max(net_mm3, gross_mm3 - kerf_mm3)
    return MachiningMassBalanceDTO(
        purchased_kg=0.0 if rework else gross_mm3 * factor,
        customer_part_kg=gross_mm3 * factor if rework else 0.0,
        before_machining_kg=before_machining * factor,
        finished_part_kg=net_mm3 * factor,
        saw_kerf_kg=max(0.0, gross_mm3 - before_machining) * factor,
        chips_kg=(before_machining - net_mm3) * factor,
    )


def _money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _route_drilling(
    drills: tuple[RouteDrilling, ...],
    rates: MasterDataRates,
    kq: float,
    kwear: Decimal,
    kits: tuple[ToolKit, ...] = (),
    operation_basket: ToolBasketRate | None = None,
) -> tuple[float, Decimal, list[CalculationTimeLineDTO], list[str], list[str]]:
    tool = ZERO
    terms: list[CalculationTimeLineDTO] = []
    missing: list[str] = []
    risks: list[str] = []
    for index, drill in enumerate(drills):
        diameter = drill.diameter_mm
        kit = kits[index] if kits else ()
        drill_type = next((entry.drill_type for entry in kit if entry.drill_type), None)
        feed = _drill_feed(diameter, drill_type or "CARBIDE", rates.drilling_bands)
        if feed is None or feed <= 0:
            missing.append(f"Для сверления Ø{diameter:g} мм нужна подача из НСИ.")
            continue
        depth = drill.depth_mm + NORMS.drill_approach_mm
        factor, risk = peck_drilling_factor(depth, diameter)
        if risk:
            risks.append(f"Ø{diameter:g} мм: {risk}")
        distance = drill.count * depth
        effective_feed = feed * kq / factor
        minutes = distance / effective_feed
        terms.append(
            _time(
                f"Сверление {drill.count} × Ø{diameter:g} мм",
                minutes,
                distance,
                "мм",
                effective_feed,
            )
        )
        charge = (
            _kit_charge(kit, minutes, kwear, drill.count)
            if kit else _drill_tool_charge(drill, "CARBIDE", minutes, rates, kwear)
        )
        if charge is None and operation_basket is not None:
            charge = _tool_charge(minutes, operation_basket, kwear)
        if charge is None:
            missing.append(f"Для сверления Ø{diameter:g} мм нужна корзина инструмента.")
        else:
            tool += charge
    return math.fsum(line.minutes for line in terms), tool, terms, missing, risks


def _time(
    title: str, minutes: float, basis: float, unit: str, rate: float | None = None
) -> CalculationTimeLineDTO:
    return CalculationTimeLineDTO(
        title=title,
        minutes=minutes,
        basis=basis,
        basis_unit=unit,
        effective_rate=(
            rate if rate is not None else basis / minutes if minutes > 0 else None
        ),
        time_source=TimeSourceDTO(kind="q_s_estimate", reference="Q/S и подачи из НСИ"),
        phase="cutting",
    )


def _priced_operation(
    code: str,
    name: str,
    rate: Decimal,
    *,
    minutes: float,
    cost: Decimal,
    batch: int,
    setup: float = 0.0,
    reinstallation: float = 0.0,
    tools: Decimal = ZERO,
    tool_source: str | None = None,
    times: tuple[CalculationTimeLineDTO, ...] = (),
    phase: Literal["main", "rough", "finish", "inner"] | None = None,
    pending: str | None = None,
    step_ids: list[str] | None = None,
    rate_source: str | None = None,
    auxiliary_source: str | None = None,
) -> OperationBreakdownDTO:
    charge_specs = (
        ("Работа оборудования", minutes, "мин/дет", 1),
        ("Переустановка и привязка", reinstallation, "мин/дет", 1),
        ("Наладка на партию", setup, f"мин / {batch} дет.", batch),
    )
    charges = [
        CalculationChargeDTO(
            title=title,
            amount=_money(_decimal(basis) * rate / divisor),
            basis=basis,
            basis_unit=unit,
            rate=rate,
            rate_unit="₽/мин",
            source=(
                f"Набор норм №{NORMS.version}"
                if title == "Переустановка и привязка"
                else f"НСИ · {rate_source or code}"
            ),
        )
        for title, basis, unit, divisor in charge_specs
        if basis != 0 or title == "Работа оборудования"
    ]
    rounded_cost = _money(cost)
    adjustment = rounded_cost - sum((line.amount for line in charges), Decimal(0))
    if adjustment:
        charges.append(CalculationChargeDTO(title="Округление", amount=adjustment))
    if tools != 0:
        charges.append(
            CalculationChargeDTO(
                title="Инструмент",
                amount=_money(tools),
                source=tool_source or "Инструментальные корзины",
            )
        )
    time_lines = [line for line in times if line.minutes != 0]
    if time_lines:
        overhead = minutes - math.fsum(line.minutes for line in time_lines)
        if abs(overhead) > 1e-8:
            time_lines.append(
                CalculationTimeLineDTO(
                    title="Вспомогательное время",
                    minutes=overhead,
                    time_source=TimeSourceDTO(
                        kind="rule_estimate", reference=f"Набор норм №{NORMS.version}"
                    ),
                    phase="auxiliary",
                )
            )
    if auxiliary_source is not None:
        time_lines.append(
            CalculationTimeLineDTO(
                title=name,
                minutes=minutes,
                time_source=TimeSourceDTO(
                    kind="published_norm", reference=f"НСИ · {auxiliary_source}"
                ),
                phase="auxiliary",
            )
        )
    return OperationBreakdownDTO(
        code=code,
        name=name,
        machine_time_min=round(minutes, 3),
        setup_time_min=setup,
        execution="manual" if auxiliary_source is not None else "machine",
        charged_minutes_per_part=_decimal(minutes) + _decimal(reinstallation),
        reinstallation_time_min=reinstallation,
        setup_time_source=(
            TimeSourceDTO(kind="published_norm", reference=f"НСИ · {code}")
            if setup
            else None
        ),
        machine_rate_per_min=rate,
        cost=rounded_cost,
        tool_cost=_money(tools),
        pending_reason=pending,
        phase=phase,
        time_lines=time_lines or None,
        charges=charges,
        route_step_ids=step_ids or None,
    )


def _material_charges(
    request: CalculateRequestDTO,
    gross: Decimal,
    net: Decimal,
    scrap_rate: Decimal,
    total: Decimal,
) -> list[CalculationChargeDTO]:
    if request.blank_strategy == "REWORK_ONLY":
        return [CalculationChargeDTO(title="Заготовка заказчика", amount=_money(total))]
    price = request.material.cost_per_kg
    lines = [
        CalculationChargeDTO(
            title="Заготовка",
            amount=_money(gross * price),
            basis=float(gross),
            basis_unit="кг",
            rate=price,
            rate_unit="₽/кг",
            source=(
                "Справочник материалов"
                if request.material_id is not None
                and request.material_override_reason is None
                else "Свойства материала из запроса"
            ),
        ),
        CalculationChargeDTO(
            title="Зачёт отходов",
            amount=_money(-(gross - net) * scrap_rate),
            basis=float(gross - net),
            basis_unit="кг",
            rate=scrap_rate,
            rate_unit="₽/кг",
            source="Цена лома с учётом доли возврата",
        ),
    ]
    adjustment = _money(total) - sum((line.amount for line in lines), Decimal(0))
    if adjustment:
        lines.append(CalculationChargeDTO(title="Округление", amount=adjustment))
    return lines
