from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from uuid import UUID

from app.domain.dto.calculation import CalculateRequestDTO, CooperationBreakdownDTO
from app.domain.dto.procurement import (
    StockProcurementTermsDTO,
    StockProcurementVariantDTO,
)
from app.domain.dto.route import SteppedShaftReportDTO
from app.domain.dto.separate_cost import (
    ARTICLE_TITLES,
    DIRECT_ARTICLES,
    ChargedTimeDTO,
    CostAmountDTO,
    CostArticle,
    CostLevelDTO,
    CostLineDTO,
    CostPolicyVersionDTO,
    EnergyLineDTO,
    PercentRuleDTO,
    SeparateCostReportDTO,
    ShaftCostNormsVersionDTO,
    SplitCenterProfileDTO,
    StepTimeNormDTO,
    ToolCostFactorsDTO,
    ToolItemChargeDTO,
)
from app.domain.dto.time_norms import TimeSourceDTO
from app.domain.dto.tool_basket import TOOL_RESOURCE_LABELS, ToolItemDTO
from app.domain.dto.tool_registry import TOOL_REGISTRY_CODE, ToolRegistryItemDTO
from app.domain.engine.costing import (
    AuxiliaryRate,
    CooperationRate,
    ToolBasketRate,
    _cooperation_qty,
)
from app.domain.engine.geometry import GeometryMetrics
from app.domain.engine.tool_registry_costing import (
    item_usage_rate,
    registry_cost_factors,
    registry_item_for_ledger,
)
from app.domain.machining_norms import MACHINING_NORMS_V1 as NORMS

ZERO = Decimal("0")
CENT = Decimal("0.01")
MATERIAL_ARTICLES: tuple[CostArticle, ...] = (
    "material_purchase",
    "scrap_credit",
    "material_tzr",
)
LABOR_ARTICLES: tuple[CostArticle, ...] = ("labor", "additional_labor")


@dataclass(frozen=True)
class SeparateCostInputs:
    geometry: GeometryMetrics
    shaft: SteppedShaftReportDTO
    route_key: str
    policy: CostPolicyVersionDTO | None
    norms: ShaftCostNormsVersionDTO | None
    profiles: dict[str, SplitCenterProfileDTO]
    baskets: dict[str, ToolBasketRate]
    basket_items: dict[str, dict[UUID, ToolItemDTO]]
    auxiliary: tuple[AuxiliaryRate, ...]
    cooperation: tuple[CooperationRate, ...]
    center_groups: dict[str, str]
    center_ids: dict[str, int]
    procurement_terms: StockProcurementTermsDTO | None = None
    registry_items: dict[UUID, ToolRegistryItemDTO] = field(default_factory=dict)
    registry_uses_cutting_time: bool = False  # Старые снимки начисляли по Тшт.


def sum_known(values: Iterable[Decimal | None]) -> Decimal | None:
    total = ZERO
    for value in values:
        if value is None:
            return None
        total += value
    return total


class CostLedger:
    def __init__(self, batch_size: int, policy: CostPolicyVersionDTO | None) -> None:
        self._batch = batch_size
        self._rounding = (
            ROUND_HALF_EVEN
            if policy and policy.rounding == "HALF_EVEN"
            else ROUND_HALF_UP
        )
        self.lines: list[CostLineDTO] = []

    def round_batch_money(self, batch: Decimal) -> Decimal:
        return batch.quantize(CENT, rounding=self._rounding)

    def amount(self, batch: Decimal | None) -> CostAmountDTO:
        if batch is None:
            return CostAmountDTO(batch=None, unit=None)
        rounded = self.round_batch_money(batch)
        return CostAmountDTO(
            batch=rounded,
            unit=(rounded / self._batch).quantize(CENT, rounding=self._rounding),
        )

    def total(self, codes: Iterable[CostArticle]) -> Decimal | None:
        selected = set(codes)
        return sum_known(
            line.amount.batch for line in self.lines if line.code in selected
        )

    def post(
        self,
        code: CostArticle,
        source: str,
        basis: Decimal | None,
        basis_unit: str | None,
        rate: Decimal | None,
        rate_unit: str | None,
        batch: Decimal | None,
        *,
        timing: ChargedTimeDTO | None = None,
        missing: str | None = None,
        title: str | None = None,
        tool_item: ToolItemChargeDTO | None = None,
    ) -> CostLineDTO:
        line = CostLineDTO(
            code=code,
            title=title or ARTICLE_TITLES[code],
            source=source,
            basis=basis,
            basis_unit=basis_unit,
            rate=rate,
            rate_unit=rate_unit,
            step_id=timing.step_id if timing else None,
            setup_number=timing.setup_number if timing else None,
            is_setup=timing.is_setup if timing else False,
            amount=self.amount(batch),
            missing_reason=missing if batch is None else None,
            tool_item=tool_item,
        )
        self.lines.append(line)
        return line

    def percent(
        self, code: CostArticle, rule: PercentRuleDTO | None, source: str
    ) -> None:
        basis = self.total(rule.base) if rule else None
        rate = rule.percent if rule else None
        amount = (
            ZERO
            if rate == 0
            else (
                basis * rate / 100 if basis is not None and rate is not None else None
            )
        )
        self.post(
            code,
            source,
            basis,
            "₽",
            rate,
            "%",
            amount,
            missing=f"Нет правила или базы начисления «{ARTICLE_TITLES[code]}».",
        )


def _regrind_multipliers(regrindable: bool) -> tuple[Decimal, int]:
    if regrindable:
        return (
            1 + NORMS.tool_regrind_replacement_fraction * NORMS.tool_regrind_count,
            1 + NORMS.tool_regrind_count,
        )
    return Decimal("1"), 1


def _basket_rate(basket: ToolBasketRate) -> Decimal:
    cost_multiplier, resource_multiplier = _regrind_multipliers(basket.regrindable)
    life = Decimal(str(basket.tool_life_min)) * resource_multiplier
    return basket.tool_set_cost * cost_multiplier / life


def _mul(left: Decimal | None, right: Decimal | None) -> Decimal | None:
    return left * right if left is not None and right is not None else None


def _step_tools(
    ledger: CostLedger,
    timing: ChargedTimeDTO,
    minutes: Decimal | None,
    standard: StepTimeNormDTO | None,
    request: CalculateRequestDTO,
    inputs: SeparateCostInputs,
    norm_source: str,
) -> None:
    tool_code = standard.tool_basket_code if standard else None
    from_registry = tool_code == TOOL_REGISTRY_CODE
    if (
        from_registry
        and inputs.registry_uses_cutting_time
        and timing.cutting_minutes_per_part is not None
    ):
        minutes = timing.cutting_minutes_per_part * request.batch_size
    source = (
        "Реестр инструмента и оснастки"
        if from_registry
        else f"Корзина {tool_code}" if tool_code else norm_source
    )
    basket = inputs.baskets.get(tool_code) if tool_code else None
    replacement = NORMS.tool_replacement_multiplier
    if standard and tool_code and standard.tool_items is not None:
        catalog = inputs.basket_items.get(tool_code, {})
        basket_factors = None
        if basket is not None:
            cost_multiplier, resource_multiplier = _regrind_multipliers(
                basket.regrindable
            )
            basket_factors = ToolCostFactorsDTO(
                material_wear=request.material.tool_wear,
                replacement=replacement,
                regrind_cost=cost_multiplier,
                regrind_resource=resource_multiplier,
            )
        for use in standard.tool_items:
            item = catalog.get(use.item_id)
            factors = basket_factors
            entry = inputs.registry_items.get(use.item_id) if from_registry else None
            if entry is not None and not entry.blocked_reason:
                item = registry_item_for_ledger(entry)
                factors = registry_cost_factors(entry, request.material.tool_wear)
            charge = ToolItemChargeDTO(
                item_id=use.item_id, quantity=use.quantity, item=item, factors=factors
            )
            if item is None or factors is None:
                ledger.post(
                    "tools",
                    source,
                    None,
                    None,
                    None,
                    None,
                    None,
                    timing=timing,
                    title="Позиция инструмента",
                    tool_item=charge,
                    missing=(
                        entry.blocked_reason
                        if entry and entry.blocked_reason
                        else f"{source}: позиция {use.item_id} недоступна."
                    ),
                )
                continue
            unit = (
                "шт" if item.resource_unit == "parts"
                else TOOL_RESOURCE_LABELS[item.resource_unit]
            )
            consumption = _tool_usage(
                item, entry, inputs.registry_items, minutes, request.batch_size
            )
            basis = _mul(consumption, Decimal(use.quantity))
            rate = item_usage_rate(item, factors)
            ledger.post(
                "tools",
                source,
                basis,
                unit,
                rate,
                f"₽/{unit}",
                _mul(basis, rate),
                timing=timing,
                title=item.name,
                tool_item=charge,
                missing=(
                    f"{timing.title} — уточните время или ресурс совместимой пластины."
                ),
            )
        return

    basket_rate = (
        _basket_rate(basket) * request.material.tool_wear * replacement
        if basket
        else (ZERO if standard and tool_code is None else None)
    )
    ledger.post(
        "tools",
        source,
        minutes,
        "мин",
        basket_rate,
        "₽/мин",
        _mul(minutes, basket_rate),
        timing=timing,
        missing=f"{timing.title} — нужны время и настроенная корзина инструмента.",
    )


def _tool_usage(
    item: ToolItemDTO,
    entry: ToolRegistryItemDTO | None,
    registry_items: dict[UUID, ToolRegistryItemDTO],
    minutes: Decimal | None,
    batch_size: int,
) -> Decimal | None:
    if item.resource_unit == "minutes":
        return minutes
    if item.resource_unit == "insert_changes":
        if entry is None or entry.linked_insert_id is None or minutes is None:
            return None
        insert = registry_items.get(UUID(int=entry.linked_insert_id))
        if insert is None or insert.resource_unit != "minutes":
            return None
        return minutes / insert.resource
    return Decimal(batch_size)


def _machine_costs(
    ledger: CostLedger,
    timing: ChargedTimeDTO,
    minutes: Decimal | None,
    profile: SplitCenterProfileDTO,
    tariff: Decimal | None,
    source: str,
) -> EnergyLineDTO:
    hours = None if minutes is None else minutes / 60
    operator = _mul(hours, timing.operator_fraction)
    ledger.post(
        "labor",
        source,
        operator,
        "ч",
        profile.operator_rate_per_hour,
        "₽/ч",
        ZERO if operator == 0 else _mul(operator, profile.operator_rate_per_hour),
        timing=timing,
        missing=f"{timing.title} — нужны время, доля участия и ставка оператора.",
    )
    ledger.post(
        "depreciation",
        source,
        hours,
        "ч",
        profile.depreciation_per_hour,
        "₽/ч",
        _mul(hours, profile.depreciation_per_hour),
        timing=timing,
        missing=f"{timing.title} — нужны время и ставка амортизации.",
    )
    kwh = _mul(_mul(hours, profile.electric_power_kw), profile.electric_load_factor)
    energy = ledger.post(
        "energy",
        source,
        kwh,
        "кВт·ч",
        tariff,
        "₽/кВт·ч",
        _mul(kwh, tariff),
        timing=timing,
        missing=(
            f"{timing.title} — нужны время, электрическая мощность, нагрузка и тариф."
        ),
    )
    return EnergyLineDTO(
        step_id=timing.step_id,
        setup_number=timing.setup_number,
        is_setup=timing.is_setup,
        center_code=timing.center_code,
        power_kw=profile.electric_power_kw,
        hours=hours,
        load_factor=profile.electric_load_factor,
        tariff_per_kwh=tariff,
        kwh=kwh,
        amount=energy.amount,
    )


def _cooperation(
    request: CalculateRequestDTO,
    inputs: SeparateCostInputs,
    ledger: CostLedger,
    mass_kg: Decimal,
) -> list[CooperationBreakdownDTO]:
    by_id = {rate.service_id: rate for rate in inputs.cooperation}
    rows = []
    for item in request.cooperation:
        rate = by_id[item.service_id]
        quantity = _cooperation_qty(
            rate.unit,
            float(mass_kg),
            inputs.geometry.a_surf_mm2 / 10_000,
            item.qty_override,
        )
        quantity_batch = max(quantity * request.batch_size, rate.min_lot_qty or ZERO)
        line = ledger.post(
            "cooperation",
            rate.name,
            quantity_batch,
            rate.unit,
            rate.price_per_unit,
            f"₽/{rate.unit}",
            quantity_batch * rate.price_per_unit,
        )
        assert line.amount.unit is not None
        rows.append(
            CooperationBreakdownDTO(
                name=rate.name,
                unit=rate.unit,
                qty=quantity_batch / request.batch_size,
                unit_price=rate.price_per_unit,
                cost=line.amount.unit,
            )
        )
    return rows


def _post_procurement(ledger: CostLedger, purchase: StockProcurementVariantDTO) -> None:
    is_piece = purchase.selection.mode == "cut_piece"
    unit = "отрезок" if is_piece else "хлыст"
    source = f"НСИ · {purchase.selection.length_mm.normalize():f} мм"
    ledger.post(
        "material_purchase",
        source,
        Decimal(purchase.quantity),
        unit,
        purchase.price,
        f"₽/{unit}",
        purchase.purchase_cost,
        title="Закупка готовых отрезков" if is_piece else "Закупка хлыстов",
        missing=f"Укажите цену за {unit} в НСИ.",
    )
    if purchase.selection.mode == "bar_with_cutting":
        ledger.post(
            "material_purchase",
            "НСИ",
            Decimal(purchase.cuts),
            "рез",
            purchase.cutting_price,
            "₽/рез",
            purchase.cutting_cost,
            title="Резка поставщика",
            missing="Укажите цену резки поставщика в НСИ.",
        )
    if purchase.reusable_kg:
        ledger.post(
            "scrap_credit",
            "Остаток после раскроя",
            purchase.reusable_kg,
            "кг",
            -purchase.reusable_rate,
            "₽/кг",
            -purchase.reusable_credit,
            title="Зачёт делового остатка",
        )


def calculate_separate_cost(
    request: CalculateRequestDTO,
    inputs: SeparateCostInputs,
    purchase: StockProcurementVariantDTO | None = None,
) -> tuple[SeparateCostReportDTO, list[CooperationBreakdownDTO]]:
    policy, norms = inputs.policy, inputs.norms
    batch = request.batch_size
    ledger = CostLedger(batch, policy)
    time: list[ChargedTimeDTO] = []
    energy: list[EnergyLineDTO] = []
    missing = []
    if policy is None:
        missing.append("Выберите утверждённую версию политики раздельного расчёта.")
    if norms is None:
        missing.append("Для этого маршрута требуется опубликовать нормы времени.")
    norm_source = f"Нормы маршрута №{norms.version}" if norms else "Нормы маршрута"
    published = TimeSourceDTO(kind="published_norm", reference=norm_source)
    policy_source = f"Политика №{policy.version}" if policy else "Политика затрат"
    tariff = policy.energy_tariff_per_kwh if policy else None

    density = request.material.density_g_cm3
    gross = Decimal(str(inputs.geometry.v_gross_mm3)) * density / 1_000_000
    net = Decimal(str(inputs.geometry.v_net_mm3)) * density / 1_000_000
    scrap = (gross - net) * batch
    purchase_rate = request.material.cost_per_kg
    scrap_rate = (
        -request.material.scrap_price_per_kg * policy.scrap_recovery
        if policy
        else (ZERO if request.material.scrap_price_per_kg == 0 else None)
    )
    if purchase is None:
        ledger.post(
            "material_purchase",
            "Заготовка и материал",
            gross * batch,
            "кг",
            purchase_rate,
            "₽/кг",
            gross * batch * purchase_rate,
        )
    else:
        _post_procurement(ledger, purchase)
        scrap += purchase.scrap_offcut_kg
    ledger.post(
        "scrap_credit",
        policy_source,
        scrap,
        "кг",
        scrap_rate,
        "₽/кг",
        _mul(scrap, scrap_rate),
        missing="Укажите долю возврата отходов в политике.",
    )
    ledger.percent(
        "material_tzr", policy.material_tzr if policy else None, policy_source
    )

    empty_profile = SplitCenterProfileDTO()
    setups_seen: set[int] = set()
    for step in inputs.shaft.steps:
        if step.cutting_mode_check is not None:
            missing.extend(
                f"{step.title} — режим резания. {issue}"
                for issue in step.cutting_mode_check.issues
            )
        center = step.assigned_resource
        code = center.center_code if center else None
        profile = inputs.profiles.get(code, empty_profile) if code else empty_profile
        if code is None:
            missing.append(f"{step.title} — назначьте совместимый ресурс.")
        source = f"{code} · {norm_source}" if code else norm_source
        standard = norms.steps.get(step.step_id) if norms else None
        if standard is None:
            missing.append(f"{step.title} — отсутствует Тшт.")
        timing = ChargedTimeDTO(
            step_id=step.step_id,
            setup_number=step.setup_number,
            title=step.title,
            center_code=code,
            minutes_per_part=(
                standard.trajectory.minutes_per_part()
                if standard and standard.trajectory
                else (standard.minutes_per_part if standard else None)
            ),
            operator_fraction=standard.operator_fraction if standard else None,
            time_source=(standard.time_source or published) if standard else None,
            cutting_minutes_per_part=(
                standard.trajectory.cutting_minutes_per_part()
                if standard and standard.trajectory
                else None
            ),
        )
        time.append(timing)
        minutes = _mul(timing.minutes_per_part, Decimal(batch))
        energy.append(_machine_costs(ledger, timing, minutes, profile, tariff, source))

        _step_tools(ledger, timing, minutes, standard, request, inputs, norm_source)

        if step.setup_number in setups_seen:
            continue
        setups_seen.add(step.setup_number)
        setup = norms.setups.get(step.setup_number) if norms else None
        label = (
            "Наладка отрезки"
            if step.setup_number == 0
            else f"Наладка установа {step.setup_number}"
        )
        if setup is None:
            missing.append(f"{label} — отсутствует Тпз.")
        setup_timing = ChargedTimeDTO(
            step_id=step.step_id,
            setup_number=step.setup_number,
            title=label,
            is_setup=True,
            center_code=code,
            minutes_per_batch=setup.minutes_per_batch if setup else None,
            operator_fraction=setup.operator_fraction if setup else None,
            time_source=(setup.time_source or published) if setup else None,
        )
        time.append(setup_timing)
        energy.append(
            _machine_costs(
                ledger,
                setup_timing,
                setup_timing.minutes_per_batch,
                profile,
                tariff,
                source,
            )
        )

    for aux in inputs.auxiliary:
        minutes_one = Decimal(str(aux.fixed_time_min))
        minutes = minutes_one * batch
        timing = ChargedTimeDTO(
            step_id=f"aux:{aux.code}",
            title=aux.name,
            center_code=None,
            minutes_per_part=minutes_one,
            operator_fraction=Decimal("1"),
            time_source=TimeSourceDTO(
                kind="published_norm", reference=f"НСИ · {aux.code}"
            ),
        )
        time.append(timing)
        ledger.post(
            "labor",
            aux.code,
            minutes,
            "мин",
            aux.rate_per_min,
            "₽/мин",
            minutes * aux.rate_per_min,
            timing=timing,
        )
        zero_energy = ledger.post(
            "energy", aux.code, ZERO, "кВт·ч", tariff, "₽/кВт·ч", ZERO, timing=timing
        )
        energy.append(
            EnergyLineDTO(
                step_id=timing.step_id,
                center_code=None,
                power_kw=ZERO,
                hours=minutes / 60,
                load_factor=ZERO,
                tariff_per_kwh=tariff,
                kwh=ZERO,
                amount=zero_energy.amount,
            )
        )

    ledger.post(
        "special_tools",
        (
            f"Оснастка · {request.special_tool_basis.reference}"
            if request.special_tool_basis
            else "Параметры КП"
        ),
        Decimal("1"),
        "партия",
        request.special_tool_cost,
        "₽/партия",
        request.special_tool_cost,
    )
    cooperation = _cooperation(request, inputs, ledger, net)
    for article in (
        "additional_labor",
        "contributions",
        "shop_overhead",
        "plant_overhead",
        "commercial",
    ):
        ledger.percent(
            article, getattr(policy, article) if policy else None, policy_source
        )

    technology = ledger.total(DIRECT_ARTICLES)
    shop = ledger.total((*DIRECT_ARTICLES, "shop_overhead"))
    production = ledger.total((*DIRECT_ARTICLES, "shop_overhead", "plant_overhead"))
    full = ledger.total(
        (*DIRECT_ARTICLES, "shop_overhead", "plant_overhead", "commercial")
    )
    floor = ledger.total(policy.floor_articles) if policy else None
    missing.extend(line.missing_reason for line in ledger.lines if line.missing_reason)
    markup = request.margin_percent
    line = ledger.post(
        "markup",
        "Наценка КП от полной себестоимости",
        full,
        "₽",
        markup,
        "%",
        None if full is None or missing else full * markup / 100,
    )
    price = sum_known((full, line.amount.batch)) if not missing else None
    groups: tuple[tuple[str, tuple[CostArticle, ...]], ...] = (
        ("Материал", MATERIAL_ARTICLES),
        ("ФОТ", LABOR_ARTICLES),
        ("Взносы", ("contributions",)),
        ("Амортизация", ("depreciation",)),
        ("Электроэнергия", ("energy",)),
        ("Инструмент", ("tools", "special_tools")),
        ("Кооперация", ("cooperation",)),
        ("РСЭО", ("shop_overhead",)),
        ("Общехозяйственные", ("plant_overhead",)),
        ("Коммерческие", ("commercial",)),
        ("Наценка", ("markup",)),
    )
    return SeparateCostReportDTO(
        route_key=inputs.route_key,
        policy=policy,
        norms=norms,
        profiles=inputs.profiles,
        lines=ledger.lines,
        tooling_total=(
            ledger.amount(ledger.total(("tools",)))
            if any(line.tool_item is not None for line in ledger.lines)
            else None
        ),
        energy=energy,
        time=time,
        technology=ledger.amount(technology),
        shop=ledger.amount(shop),
        production=ledger.amount(production),
        full=ledger.amount(full),
        floor=ledger.amount(floor),
        price=ledger.amount(price),
        structure=[
            CostLevelDTO(title=title, amount=ledger.amount(ledger.total(codes)))
            for title, codes in groups
        ],
        missing=list(dict.fromkeys(missing)),
    ), cooperation
