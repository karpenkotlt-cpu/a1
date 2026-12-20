import asyncio
import hashlib
import json
import logging
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from itertools import pairwise
from typing import TypeVar

from app.core.audit_context import current_user_id
from app.core.config import settings
from app.db.models import ToolBasket as ToolBasketRow
from app.db.models.enums import CoefficientType
from app.domain.dto.calculation import (
    BatchPriceDTO,
    CalculateRequestDTO,
    CalculationReportDTO,
    CalculationResultDTO,
    CalculationSelectionDTO,
    HoleArrayFeature,
    MaterialInputDTO,
    OperationBreakdownDTO,
    ProfileZoneDTO,
    RectPocketFeature,
    SandboxOverrideDTO,
    T1Template,
    T2Template,
    TemplateElementMatchDTO,
)
from app.domain.dto.procurement import (
    StockProcurementReportDTO,
    StockProcurementTermsDTO,
)
from app.domain.dto.recognition import PartRecognitionResult, RecognitionSource
from app.domain.dto.route import ResourceCandidate, SteppedShaftReportDTO
from app.domain.dto.separate_cost import (
    ChargedTimeDTO,
    CostPolicyVersionDTO,
    SeparateCostReportDTO,
    SplitCenterProfileDTO,
)
from app.domain.dto.step_residual import StepResidualReview
from app.domain.dto.stock import StockVariantDTO
from app.domain.dto.tool_access import ToolAccessReport
from app.domain.dto.tool_basket import ToolItemDTO
from app.domain.dto.tool_registry import TOOL_REGISTRY_CODE, ToolRegistryItemDTO
from app.domain.engine import (
    aps,
    axial_route,
    feature_pipeline,
    geometry,
    scad_metrics,
    template_match,
    volume_guard,
)
from app.domain.engine.aps import get_dynamic_margin_multiplier
from app.domain.engine.calendar_planning import plan_machine_setups
from app.domain.engine.costing import (
    AuxiliaryRate,
    CooperationRate,
    DrillingBand,
    FeatureCostingEngine,
    MasterDataRates,
    ModelCostingInputs,
    OperationRates,
    RouteCostZone,
    ToolBasketRate,
    ToolKit,
    ZoneRate,
    machining_mass_balance,
    template_setup_count,
)
from app.domain.engine.prismatic_surfaces import REVIEW_STEP
from app.domain.engine.process_planner import OperationRequirements
from app.domain.engine.resource_calendar import calendar_period
from app.domain.engine.route_resources import (
    CenterCapability,
    assess_operation,
    check_turning_cutting_mode,
)
from app.domain.engine.separate_costing import (
    MATERIAL_ARTICLES,
    CostLedger,
    SeparateCostInputs,
    calculate_separate_cost,
    sum_known,
)
from app.domain.engine.stock_procurement import plan_stock_procurement
from app.domain.engine.tolerance import tolerance_rule
from app.domain.machining_norms import MACHINING_NORMS_V1
from app.domain.setup_reference import (
    evaluate_setup_reference,
    source_mismatch,
    validate_manual_faces,
)
from app.repositories.uow import UnitOfWork
from app.services import (
    mesh_route,
    model_pipeline,
    scad_compiler,
    solidcraft,
    step_import,
)
from app.services.cost_policy_service import CostPolicyService
from app.services.master_data_service import MasterDataService
from app.services.material_service import MaterialService
from app.services.nsi_cache import nsi_cache_scope, nsi_cached_async
from app.services.part_recognition import apply_residual_decision, recognize_part
from app.services.pricing_snapshot import (
    IntegralPricingSnapshot,
    ModelPricingSnapshot,
    PricingSnapshot,
    SeparatePricingSnapshot,
)
from app.services.recommendations import build_recommendations
from app.services.resource_calendar_service import ResourceCalendarService
from app.services.route_ledger import build_route_ledger
from app.services.shaft_report import (
    analyze_stepped_shaft,
    build_shaft_report,
    round_stock_snapshot,
)
from app.services.step_residual_approval import residual_review
from app.services.step_tool_access import (
    check_step_tool_access,
    tool_access_review_reasons,
)
from app.services.stock_comparison import compare_stocks
from app.services.tool_registry_service import ToolRegistryService

logger = logging.getLogger(__name__)

TEMPLATE_OPERATION = {
    "T1_STEPPED_SHAFT": "TURN_CNC_EXT",
    "T2_BUSHING": "TURN_CNC_EXT",
    "T3_FLANGE": "TURN_CNC_EXT",
    "T4_PLATE": "MILL_CNC_FACE",
    "T5_HOUSING": "MILL_CNC_FACE",
}

INNER_OPERATION = {
    "T2_BUSHING": "TURN_CNC_INT",
}

DEFAULT_TOLERANCE_MULTIPLIER = 1.0

LADDER_BATCHES = (1, 5, 10, 25, 50, 100)

COOPERATION_TYPE_TITLES = {
    "HEAT_TREATMENT": "Термообработка",
    "GALVANIZING": "Гальваника",
    "ANODIZING": "Анодирование",
    "LASER_CUT": "Лазерная резка",
    "PAINTING": "Окраска",
}


def _to_basket_rate(basket: ToolBasketRow) -> ToolBasketRate:
    return ToolBasketRate(
        operation_group=basket.operation_group,
        tool_set_cost=basket.tool_set_cost,
        tool_life_min=float(basket.tool_life_min),
        regrindable=basket.regrindable,
        diameter_from_mm=(
            float(basket.diameter_from_mm)
            if basket.diameter_from_mm is not None
            else None
        ),
        diameter_to_mm=(
            float(basket.diameter_to_mm) if basket.diameter_to_mm is not None else None
        ),
    )


class CalculationDataError(Exception):
    pass


class CalculationRevisionChanged(CalculationDataError):
    def __init__(self) -> None:
        super().__init__("НСИ обновилась. Повторите расчёт и проверьте цену.")


_MachiningRate = TypeVar("_MachiningRate", OperationRates, ZoneRate)


def _bind_resource_rate(
    rate: _MachiningRate,
    resources: dict[str, list[ResourceCandidate | None]],
    missing: list[str],
    unpriced: set[str],
) -> _MachiningRate:
    selected = resources.get(rate.code)
    if not selected:
        return rate
    rated = [
        candidate
        for candidate in selected
        if candidate is not None
        and candidate.machine_rate_per_min is not None
        and candidate.machine_rate_per_min > 0
    ]
    tariffs = {
        (candidate.machine_rate_per_min, candidate.group_code) for candidate in rated
    }
    if len(rated) == len(selected) and len(tariffs) == 1:
        tariff, group = tariffs.pop()
        assert tariff is not None
        return replace(
            rate,
            machine_rate_per_min=tariff,
            work_center_group=group or rate.work_center_group,
        )
    if len(rated) != len(selected):
        missing.append(
            f"{rate.code}: назначьте совместимый станок с тарифом для каждого установа."
        )
    else:
        missing.append(
            f"{rate.code}: установы имеют разные тарифы или группы. "
            "Уточните раздельное начисление по ресурсам."
        )
    unpriced.add(rate.code)
    return replace(rate, machine_rate_per_min=Decimal(0), work_center_group="")


@dataclass(frozen=True)
class ScadGeometry:
    metrics: geometry.GeometryMetrics
    mesh: scad_metrics.MeshMeasurements
    stl_bytes: bytes
    stock_options: tuple[geometry.RoundStock, ...] = ()
    procurement_terms: StockProcurementTermsDTO | None = None
    stock_box_mm: tuple[float, float, float] | None = None
    morphology: str | None = None


@dataclass(frozen=True)
class ModelPricingInputs:
    costing: ModelCostingInputs
    codes: tuple[str, str | None]
    stock_options: tuple[geometry.RoundStock, ...]
    route: mesh_route.SuggestedRouteDTO | None = None
    review_reasons: tuple[str, ...] = ()
    recognition: PartRecognitionResult | None = None
    step_residual_review: StepResidualReview | None = None
    step_tool_access: ToolAccessReport | None = None
    # Шаблонные элементы против геометрии модели и информационные пометки
    # (элемент вне модели исключён — цена не блокируется).
    template_matches: tuple[TemplateElementMatchDTO, ...] = ()
    notes: tuple[str, ...] = ()


# Коды зон маршрута, которыми тарификуется шаблонный элемент.
_TEMPLATE_ZONE_CODES: dict[str, tuple[str, ...]] = {
    "HOLE_ARRAY": ("DRILL_CNC",),
    "RECT_POCKET": ("MILL_CNC_D", "KEYWAY_CUT"),
}


def _uncovered_template_reasons(
    matches: tuple[TemplateElementMatchDTO, ...],
    zones: tuple[RouteCostZone, ...],
) -> list[str]:
    """Элемент есть в модели, но маршрут его обработку не тарифицирует.

    В отличие от элемента вне модели такой пропуск занижает цену, поэтому
    он удерживает КП в черновике до подтверждения маршрута.
    """
    reasons: list[str] = []
    for match in matches:
        if match.status == "outside_model":
            continue
        prefixes = _TEMPLATE_ZONE_CODES[match.kind]
        if not any(zone.code.startswith(prefixes) for zone in zones):
            reasons.append(
                f"Элемент «{match.label}» есть в модели, но маршрут не включает "
                "его обработку. Требуется подтверждение маршрута."
            )
    return reasons


def _attach_template_matches(
    result: CalculationResultDTO, prepared: ModelPricingInputs
) -> None:
    """Пометки о шаблонных элементах попадают в отчёт: исключённые вне модели
    и найденные частично — предупреждениями, все — в template_elements."""
    if prepared.template_matches:
        result.template_elements = list(prepared.template_matches)
    if prepared.notes:
        result.warnings = list(dict.fromkeys([*result.warnings, *prepared.notes]))


class CalculationService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def _operation_rates(self, code: str) -> OperationRates | None:
        async def load() -> OperationRates | None:
            operation = await self._uow.operations.get_by_code(code)
            if operation is None:
                return None
            base_rate = await self._uow.operations.get_base_rate(operation.id)
            if base_rate is None:
                return None
            machine_rate = await self._uow.work_centers.get_rate_for_group(
                operation.work_center_group
            )
            if machine_rate is None or machine_rate <= Decimal("0"):
                return None
            return OperationRates(
                code=operation.code,
                name=operation.name,
                q_rough_cm3_min=float(base_rate.q_rough_cm3_min),
                s_finish_dm2_min=float(base_rate.s_finish_dm2_min),
                setup_time_min=float(operation.setup_time_base_min),
                machine_rate_per_min=machine_rate,
                work_center_group=operation.work_center_group,
            )

        # P1: ставки операций кешируются по версии НСИ (инвалидация —
        # мутациями master_data/tool_baskets)
        return await nsi_cached_async(("op_rates", code), load)

    async def _basket_for(self, operation_group: str) -> ToolBasketRate | None:
        async def load() -> ToolBasketRate | None:
            basket = await self._uow.tool_baskets.get_for_operation(operation_group)
            return None if basket is None else _to_basket_rate(basket)

        return await nsi_cached_async(("basket", operation_group), load)

    async def _tool_registry(self) -> list[ToolRegistryItemDTO]:
        return await nsi_cached_async(
            ("tool_registry",), ToolRegistryService(self._uow).list_all
        )

    async def _cooperation_rates(
        self, request: CalculateRequestDTO
    ) -> tuple[CooperationRate, ...]:
        """Резолвит выбранные услуги из справочника (цены — только из БД)."""

        async def load(row_id: int) -> CooperationRate | None:
            row = await self._uow.cooperation_services.get(row_id)
            if row is None:
                return None
            title = COOPERATION_TYPE_TITLES.get(
                row.service_type.value, row.service_type.value
            )
            name = f"{title} ({row.contractor})" if row.contractor else title
            return CooperationRate(
                service_id=row.id,
                name=name,
                unit=row.unit.value,
                price_per_unit=row.price_per_unit,
                min_lot_qty=row.min_lot_qty,
            )

        rates: list[CooperationRate] = []
        for line in request.cooperation:
            rate = await nsi_cached_async(
                ("coop", str(line.service_id)),
                partial(load, line.service_id),
            )
            if rate is None:
                raise CalculationDataError(
                    f"Услуга кооперации id={line.service_id} не найдена"
                )
            rates.append(rate)
        return tuple(rates)

    @asynccontextmanager
    async def _consistent_nsi(
        self, request: CalculateRequestDTO
    ) -> AsyncIterator[tuple[CalculateRequestDTO, dict[str, object]]]:
        revision = await self._uow.nsi_revision()
        material_id = request.material_id
        reason = request.material_override_reason
        source: dict[str, object] = {
            "nsi_revision": revision,
            "material_id": material_id,
            "material_source": "nsi" if material_id and reason is None else "manual",
        }
        with nsi_cache_scope(self._uow.session.get_bind(), revision):
            if material_id is not None:
                material = await MaterialService(self._uow).get(material_id)
                if material is None:
                    raise CalculationDataError(f"Материал id={material_id} не найден.")
                if reason is None:
                    request = request.model_copy(
                        update={
                            "material": MaterialInputDTO(
                                iso_group=material.iso_group,
                                k_mach_rough=material.machinability_factor,
                                k_mach_finish=(
                                    material.k_mach_finish
                                    or material.machinability_factor
                                ),
                                density_g_cm3=material.density_g_cm3,
                                cost_per_kg=material.cost_per_kg,
                                scrap_price_per_kg=material.scrap_price_per_kg,
                                tool_wear=material.tool_wear or Decimal("1.00"),
                            )
                        }
                    )
            if source["material_source"] == "manual":
                source["manual_material"] = {
                    "author_id": current_user_id.get(),
                    "reason": reason,
                }
            yield request, source
            if revision != await self._uow.nsi_revision():
                raise CalculationRevisionChanged()

    async def calculate(self, request: CalculateRequestDTO) -> CalculationResultDTO:
        async with self._consistent_nsi(request) as (effective, source):
            return await self._calculate(effective, source)

    async def _calculate(
        self, request: CalculateRequestDTO, source: dict[str, object]
    ) -> CalculationResultDTO:
        selection = self._select_calculation(request)
        scad = None
        pricing: (
            IntegralPricingSnapshot | ModelPricingSnapshot | SeparatePricingSnapshot
        )
        if request.calculation_mode == "separate":
            scad = await self._scad_geometry(request, with_stock_comparison=True)
            inputs = await self._separate_inputs(request, scad)
            result = self._run_separate(request, inputs)
            funds = await self._uow.capacity_loads.get_for_groups(
                set(inputs.center_groups.values())
            )
            period = calendar_period(request.capacity_horizon_days)
            entries = await ResourceCalendarService(self._uow).read_for_route(
                inputs.center_ids, period
            )
            pricing = SeparatePricingSnapshot(
                inputs=inputs,
                funds={
                    row.work_center_group: aps.CapacityFund(
                        row.horizon_days,
                        row.total_fund_minutes,
                        row.scheduled_minutes,
                        row.last_updated,
                    )
                    for row in funds
                },
                calendar_period=period,
                calendar_entries=entries,
            )
            self._attach_separate_capacity(request, result, pricing)
        elif selection.geometry_method == "model":
            result, pricing = await self._calculate_model(request)
        else:
            scad = await self._scad_geometry(request, with_stock_comparison=True)
            rates, shaft = await self._build_rates(request, scad)
            result = self._run_scad(request, rates, scad)
            pricing = IntegralPricingSnapshot(
                rates=rates, geometry=scad.metrics if scad else None
            )
            if shaft is not None:
                turning = {"facing", "turning_rough", "turning_finish"}
                by_phase = {
                    "main": turning,
                    "rough": turning - {"turning_finish"},
                    "finish": {"turning_finish"},
                }
                for operation in result.operations:
                    codes = by_phase.get(operation.phase or "", set())
                    if operation.code == "SAW_CUT":
                        codes = {"sawing"}
                    operation.route_step_ids = (
                        sorted(
                            step.step_id
                            for step in shaft.steps
                            if step.operation_code in codes
                        )
                        or None
                    )
                if result.report is None:
                    result.report = CalculationReportDTO(schema_version=1)
                result.report.stepped_shaft = shaft
        report = result.report
        selected_stock = scad.metrics.round_stock if scad else None
        if (
            report is not None
            and scad is not None
            and request.calculation_mode == "integral"
        ):
            report.stock_procurement = self._procurement_report(
                request, selected_stock, scad.procurement_terms, None
            )
        if (
            scad
            and scad.stock_options
            and selected_stock
            and request.material_id is not None
            and report
            and report.stepped_shaft
        ):
            capabilities = await self._route_capabilities()
            report.stock_comparison = compare_stocks(
                request,
                scad.stock_options,
                selected_stock,
                scad.metrics.v_net_mm3,
                capabilities,
                report.separate_cost.policy if report.separate_cost else None,
            )
        elif scad is not None and request.uses_mesh_stock:
            await self._add_mesh_stock_comparison(
                request, result, scad.stock_options, selected_stock
            )
            report = result.report
        if result.report is not None and result.report.recognition is not None:
            selection = selection.model_copy(update={"geometry_source": "step"})
        self._apply_selection(request, selection, result)
        if result.report is not None and result.report.stock_comparison is not None:
            await self._evaluate_stock_variants(request, result, pricing)
        result.rates_snapshot = {
            **(result.rates_snapshot or {}),
            **source,
            "effective_material": request.material.model_dump(mode="json"),
            "machining_norms": MACHINING_NORMS_V1.model_dump(mode="json"),
        }
        ledger = result.report.route_ledger if result.report else None
        if ledger is None:
            ledger = build_route_ledger(result, request)
        if ledger.rows:
            if result.report is None:
                result.report = CalculationReportDTO(schema_version=1)
            result.report.route_ledger = ledger
            report = result.report
        canonical_request = request.model_dump(mode="json")
        for field in (
            "material_id",
            "material_override_reason",
            "special_tool_basis",
            "stock_assortment_id",
            "stock_purchase",
            "blank_shape",
            "plate_dimensions_mm",
            "step_hole_review",
            "step_residual_approval",
            "step_tool_access",
            "setup_reference",
            "route_declarations",
        ):
            if canonical_request[field] is None:
                canonical_request.pop(field)
        if (
            request.setup_reference is not None
            and not request.setup_reference.manual_links
        ):
            canonical_request["setup_reference"].pop("manual_links", None)
        if request.calculation_mode == "integral":
            canonical_request.pop("calculation_mode", None)
            canonical_request.pop("capacity_horizon_days", None)
        if request.shaft_route_edit is None:
            canonical_request.pop("shaft_route_edit", None)
        separate = result.report.separate_cost if result.report is not None else None
        if separate is not None and separate.policy is not None:
            canonical_request["cost_policy_version"] = separate.policy.version
        elif request.cost_policy_version is None:
            canonical_request.pop("cost_policy_version", None)
        canonical_result = result.model_dump(
            mode="json", exclude={"calculation_version"}
        )
        for field in ("round_stock", "stock_box_mm"):
            if canonical_result[field] is None:
                canonical_result.pop(field)
        if canonical_result["template_elements"] is None:
            canonical_result.pop("template_elements")
        for operation in canonical_result["operations"]:
            if operation["pending_reason"] is None:
                operation.pop("pending_reason")
            for field in ("phase", "time_lines", "charges", "route_step_ids"):
                operation.pop(field, None)
        canonical_result.pop("material_charges", None)
        canonical_result.pop("production_cost_per_part", None)
        if result.report is None:
            canonical_result.pop("report", None)
        else:
            if result.report.separate_cost is None:
                canonical_result["report"].pop("separate_cost", None)
            else:
                separate_snapshot = canonical_result["report"]["separate_cost"]
                if separate_snapshot["tooling_total"] is None:
                    separate_snapshot.pop("tooling_total")
                for line in separate_snapshot["lines"]:
                    if line["tool_item"] is None:
                        line.pop("tool_item")
                if separate_snapshot["norms"] is not None:
                    for step in separate_snapshot["norms"]["steps"].values():
                        if step["tool_items"] is None:
                            step.pop("tool_items")
                        if step["cutting_mode"] is None:
                            step.pop("cutting_mode")
            if result.report.stepped_shaft is not None:
                canonical_result["report"]["stepped_shaft"].pop("mesh_sha256", None)
                canonical_result["report"]["stepped_shaft"].pop("cut_ref", None)
                for step in canonical_result["report"]["stepped_shaft"]["steps"]:
                    step["geometry"].pop("face_ranges", None)
                    if step["cutting_mode_check"] is None:
                        step.pop("cutting_mode_check")
            if result.report.stock_comparison is None:
                canonical_result["report"].pop("stock_comparison", None)
            else:
                for variant in canonical_result["report"]["stock_comparison"][
                    "variants"
                ]:
                    variant.pop("machining_ends_at", None)
            if result.report.capacity_load is None:
                canonical_result["report"].pop("capacity_load", None)
            elif result.report.capacity_load.calendar is None:
                canonical_result["report"]["capacity_load"].pop("calendar", None)
            if result.report.stock_procurement is None:
                canonical_result["report"].pop("stock_procurement", None)
            canonical_result["report"].pop("mesh_route", None)
            if result.report.setup_reference is None:
                canonical_result["report"].pop("setup_reference", None)
            elif result.report.setup_reference.comparison is not None:
                for check in canonical_result["report"]["setup_reference"][
                    "comparison"
                ]["geometry_checks"]:
                    if check["manual_status"] is None:
                        check.pop("manual_status")
            if result.report.recognition is None:
                canonical_result["report"].pop("recognition", None)
            else:
                recognition = canonical_result["report"]["recognition"]
                recognition.pop("step_inspection", None)
                recognition["source"].pop("mesh_angle_rad", None)
                recognition["source"].pop("initial_triangle_count", None)
                for setup in recognition["setups"]:
                    for op in setup["operations"]:
                        if op["method_basis"] is None:
                            op.pop("method_basis")
                if result.report.recognition.source.assembly_position is None:
                    recognition["source"].pop("assembly_position", None)
            if result.report.step_residual_review is None:
                canonical_result["report"].pop("step_residual_review", None)
            if result.report.step_tool_access is None:
                canonical_result["report"].pop("step_tool_access", None)
            canonical_result["report"].pop("recommendations", None)
            if result.report.route_ledger is not None:
                for row in canonical_result["report"]["route_ledger"]["rows"]:
                    row.pop("face_ranges", None)
        snapshot = {"request": canonical_request, "result": canonical_result}
        canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
        result.calculation_version = hashlib.sha256(
            canonical.encode("utf-8")
        ).hexdigest()
        if report is not None:
            report.recommendations = build_recommendations(request, report)
        result.rates_snapshot["replay"] = PricingSnapshot(
            pricing=pricing, price_blocked=result.price_per_part is None
        ).model_dump(mode="json")
        return result

    def replay(
        self, request: CalculateRequestDTO, snapshot: PricingSnapshot
    ) -> CalculationResultDTO:
        pricing = snapshot.pricing
        if isinstance(pricing, SeparatePricingSnapshot):
            result = self._run_separate(request, pricing.inputs)
            self._attach_separate_capacity(request, result, pricing)
        elif isinstance(pricing, ModelPricingSnapshot):
            result = self._run_model(request, pricing.rates, pricing.model)
        else:
            result = self._run(request, pricing.rates, pricing.geometry)
        if snapshot.price_blocked:
            result.price_per_part = None
            result.batch_total_price = None
            result.floor_price_per_part = None
        return result

    @staticmethod
    def _attach_separate_capacity(
        request: CalculateRequestDTO,
        result: CalculationResultDTO,
        pricing: SeparatePricingSnapshot,
    ) -> None:
        assert result.report is not None and result.report.separate_cost is not None
        times = result.report.separate_cost.time
        groups = pricing.inputs.center_groups
        result.report.capacity_load = aps.project_group_loads(
            times,
            request.batch_size,
            request.capacity_horizon_days,
            groups,
            pricing.funds,
        )
        result.report.capacity_load.calendar = aps.project_calendar_loads(
            times,
            request.batch_size,
            pricing.calendar_period,
            groups,
            pricing.calendar_entries,
        )

    async def sandbox(
        self, request: CalculateRequestDTO, override: SandboxOverrideDTO
    ) -> CalculationResultDTO:
        async with self._consistent_nsi(request) as (effective, _):
            return await self._sandbox(effective, override)

    async def _sandbox(
        self, request: CalculateRequestDTO, override: SandboxOverrideDTO
    ) -> CalculationResultDTO:
        """P4 «Песочница норматива»: расчёт с подменой одного норматива
        (Q/S/ставка/KIT/подача сверления) — без записи в НСИ и кеш."""
        if request.calculation_mode == "separate":
            raise CalculationDataError(
                "Для песочницы нормативов выберите интегральную ставку."
            )
        selection = self._select_calculation(request)
        if selection.geometry_method == "model":
            prepared = await self._model_inputs(request)
            rates = self._apply_override(
                await self._model_rates(request, prepared), override
            )
            result = self._run_model(request, rates, prepared.costing)
            _attach_template_matches(result, prepared)
        else:
            scad = await self._scad_geometry(request)
            rates, _shaft = await self._build_rates(request, scad)
            rates = self._apply_override(rates, override)
            result = self._run_scad(request, rates, scad)
        self._apply_selection(request, selection, result)
        return result

    @staticmethod
    def _apply_override(
        rates: MasterDataRates, o: SandboxOverrideDTO
    ) -> MasterDataRates:
        """Подменяет норматив в собранных ставках (frozen-dataclass —
        через replace). Операция обязана входить в маршрут расчёта."""

        def targets(code: str | None) -> bool:
            return code is not None and code == o.operation_code

        if o.kind in {"Q_ROUGH", "S_FINISH", "MACHINE_RATE"}:
            if not (
                targets(rates.main.code)
                or (rates.inner is not None and targets(rates.inner.code))
                or any(targets(z.code) for z in rates.zones)
            ):
                raise CalculationDataError(
                    f"Операция {o.operation_code} не входит в маршрут "
                    "эталонного расчёта — её норматив на него не влияет"
                )

            def patch(op: OperationRates) -> OperationRates:
                if not targets(op.code):
                    return op
                if o.kind == "Q_ROUGH":
                    return replace(op, q_rough_cm3_min=float(o.value))
                if o.kind == "S_FINISH":
                    return replace(op, s_finish_dm2_min=float(o.value))
                return replace(op, machine_rate_per_min=o.value)

            def patch_zone(zone: ZoneRate) -> ZoneRate:
                if not targets(zone.code):
                    return zone
                if o.kind == "Q_ROUGH":
                    return replace(zone, q_rough_cm3_min=float(o.value))
                if o.kind == "S_FINISH":
                    return replace(zone, s_finish_dm2_min=float(o.value))
                return replace(zone, machine_rate_per_min=o.value)

            return replace(
                rates,
                main=patch(rates.main),
                inner=(patch(rates.inner) if rates.inner is not None else None),
                zones=tuple(patch_zone(z) for z in rates.zones),
            )

        if o.kind == "KIT":
            return replace(rates, kit_multiplier=float(o.value))

        # DRILL_FEED: подача выбранного типа сверла во всех диапазонах Ø
        return replace(
            rates,
            drilling_bands=tuple(
                replace(
                    band,
                    carbide_feed_mm_min=(
                        float(o.value)
                        if o.drill_type == "CARBIDE"
                        else band.carbide_feed_mm_min
                    ),
                    hss_feed_mm_min=(
                        float(o.value)
                        if o.drill_type == "HSS"
                        else band.hss_feed_mm_min
                    ),
                )
                for band in rates.drilling_bands
            ),
        )

    async def ladder(self, request: CalculateRequestDTO) -> list[BatchPriceDTO]:
        async with self._consistent_nsi(request) as (effective, _):
            return await self._ladder(effective)

    async def _ladder(self, request: CalculateRequestDTO) -> list[BatchPriceDTO]:
        """Цены по тиражам: rates собираются один раз, движок чистый —
        гоняется для каждого тиража (Tпз и MOQ кооперации амортизируются).
        SCAD/модель компилируется ОДИН раз на запрос, а не в каждом прогоне."""
        selection = self._select_calculation(request)
        if request.calculation_mode == "separate":
            inputs = await self._separate_inputs(
                request, await self._scad_geometry(request)
            )
            return [
                self._batch_price(request, selection, batch, result)
                for batch in sorted({*LADDER_BATCHES, request.batch_size})
                for result in (
                    self._run_separate(
                        request.model_copy(update={"batch_size": batch}), inputs
                    ),
                )
            ]
        if selection.geometry_method == "model":
            return await self._ladder_model(request, selection)
        scad = await self._scad_geometry(request)
        rates, _shaft = await self._build_rates(request, scad)
        batches = sorted({*LADDER_BATCHES, request.batch_size})
        rows: list[BatchPriceDTO] = []
        for batch in batches:
            result = self._run_scad(
                request.model_copy(update={"batch_size": batch}),
                rates,
                scad,
            )
            rows.append(self._batch_price(request, selection, batch, result))
        return rows

    @staticmethod
    def _is_model_mode(request: CalculateRequestDTO) -> bool:
        return (
            request.base_template is None
            or (request.blank_strategy != "BAR_OR_PLATE" and bool(request.scad_code))
            or (
                request.uses_mesh_stock
                and (
                    not isinstance(request.base_template, (T1Template, T2Template))
                    or request.route_declarations is not None
                    and request.route_declarations.gear is not None
                    or request.scad_code is not None
                    and axial_route.gear_from_scad(request.scad_code) is not None
                )
            )
        )

    @classmethod
    def _select_calculation(
        cls, request: CalculateRequestDTO
    ) -> CalculationSelectionDTO:
        source = (
            "stl"
            if request.model_stl_id is not None
            else "scad" if request.scad_code else "template"
        )
        if source == "template":
            if request.blank_strategy != "BAR_OR_PLATE":
                raise CalculationDataError(
                    "Для поковки, отливки или доработки укажите геометрию модели."
                )
            method = "template"
            reason = "Размеры и съём рассчитаны по выбранному шаблону."
        elif cls._is_model_mode(request):
            method = "model"
            reason = "Геометрия детали и съём рассчитаны по модели."
            if request.plate_dimensions_mm is not None:
                reason += (
                    " Заготовка задана по размерам X × Y × Z и центрирована по детали."
                )
        else:
            method = "scad_override"
            reason = (
                "Размеры и площади измерены по SCAD, операции определены по шаблону."
            )
        # Шаблонные отверстия и карманы в модельном режиме сопоставляются
        # с геометрией автоматически в _model_inputs: элемент вне модели
        # исключается с пометкой, а не блокирует цену подтверждением.
        return CalculationSelectionDTO(
            geometry_source=source,
            geometry_method=method,
            template_type=(
                request.base_template.type
                if request.base_template is not None
                else None
            ),
            calculation_mode=request.calculation_mode,
            stock_strategy=request.blank_strategy,
            reason=reason,
            review_reasons=[],
        )

    @staticmethod
    def _apply_selection(
        request: CalculateRequestDTO,
        selection: CalculationSelectionDTO,
        result: CalculationResultDTO,
    ) -> None:
        review = list(selection.review_reasons)
        if (
            selection.geometry_method == "scad_override"
            and isinstance(request.base_template, T1Template)
            and result.mass_balance is not None
            and result.mass_balance.saw_kerf_kg > 0
            and request.calculation_mode == "integral"
            and not any(op.code == "SAW_CUT" for op in result.operations)
        ):
            review.append(
                "Для отрезки заготовки вала T1 требуется подтверждённая норма времени."
            )
        if (
            selection.geometry_method == "scad_override"
            and isinstance(request.base_template, (T1Template, T2Template))
            and result.detected_morphology == feature_pipeline.MORPHOLOGY_MILLING
        ):
            review.append(
                "Геометрия SCAD расходится с токарной классификацией шаблона."
            )
        stock_shape = None
        if result.standard_stock_diameter_mm is not None:
            stock_shape = "ROUND"
        elif result.stock_box_mm is not None or selection.geometry_method == "template":
            stock_shape = "PLATE"
        result.calculation_selection = selection.model_copy(
            update={
                "stock_shape": stock_shape,
                "detected_morphology": result.detected_morphology,
                "operation_codes": list(
                    dict.fromkeys(operation.code for operation in result.operations)
                ),
                "review_reasons": review,
            }
        )
        result.missing_normatives = list(
            dict.fromkeys([*result.missing_normatives, *review])
        )
        if result.missing_normatives:
            result.warnings = list(
                dict.fromkeys([*result.warnings, *result.missing_normatives])
            )
            result.price_per_part = None
            result.batch_total_price = None
            result.floor_price_per_part = None

    @classmethod
    def _batch_price(
        cls,
        request: CalculateRequestDTO,
        selection: CalculationSelectionDTO,
        batch: int,
        result: CalculationResultDTO,
    ) -> BatchPriceDTO:
        cls._apply_selection(request, selection, result)
        return BatchPriceDTO(
            batch_size=batch,
            price_per_part=result.price_per_part,
            batch_total_price=result.batch_total_price,
            calculation_selection=result.calculation_selection,
        )

    async def _model_inputs(
        self, request: CalculateRequestDTO, *, with_cut_source: bool = True
    ) -> ModelPricingInputs:
        """Прогоняет Delta-конвейер (1 раз) и собирает входы costing-движка
        + коды операций маршрута по морфологии сетки."""
        try:
            pipeline = await model_pipeline.run_pipeline(request)
        except model_pipeline.ModelPipelineError as exc:
            raise CalculationDataError(str(exc)) from exc
        except scad_compiler.ScadUnavailableError as exc:
            raise CalculationDataError(str(exc)) from exc
        except scad_compiler.ScadCompileError as exc:
            raise CalculationDataError(str(exc)) from exc

        step = None
        if request.model_stl_id is not None:
            try:
                step = await asyncio.to_thread(
                    step_import.load_metadata,
                    request.model_stl_id,
                    hashlib.sha256(pipeline.base_stl).hexdigest(),
                )
            except step_import.StepImportError as exc:
                raise CalculationDataError(str(exc)) from exc

        step_source = step.source if step is not None else None
        setup_reference = request.setup_reference
        if setup_reference is not None and setup_reference.manual_links:
            if step_source is None or source_mismatch(setup_reference, step_source):
                raise CalculationDataError(
                    "Ручные привязки карты относятся к другому STEP или позиции сборки."
                )
            try:
                validate_manual_faces(setup_reference, step_source)
            except ValueError as exc:
                raise CalculationDataError(str(exc)) from exc
        if request.step_hole_review is not None and (
            step_source is None
            or step_source.format != "step"
            or request.step_hole_review.mesh_sha256 != step_source.mesh_sha256
        ):
            raise CalculationDataError(
                "Выбор способа обработки относится к другой расчётной сетке STEP."
            )

        template_features = tuple(
            feature
            for feature in request.features
            if isinstance(feature, (HoleArrayFeature, RectPocketFeature))
        )
        template_matches: tuple[TemplateElementMatchDTO, ...] = ()
        notes: list[str] = []
        template_review: list[str] = []
        if template_features:
            # Шаблонные элементы без координат относятся к детали, только
            # если полость с объявленным размером есть в сетке модели.
            try:
                openings = await asyncio.to_thread(
                    template_match.stl_openings, pipeline.base_stl
                )
                template_matches = tuple(
                    template_match.match_template_features(template_features, openings)
                )
            except Exception:  # noqa: BLE001 — сопоставление вторично: сбой
                # возвращает подтверждение технологом, а не тихое
                # исключение элемента из расчёта
                logger.exception("Could not match template features to model")
                template_review.append(
                    "Шаблонные отверстия или карманы не сопоставлены с моделью. "
                    "Подтвердите элементы вручную."
                )
            else:
                notes.extend(match.note for match in template_matches if match.note)
        csg, tags, zones = model_pipeline.split_features(request)
        morphology = (
            await self._mesh_morphology(pipeline.base, pipeline.base_stl)
            if request.uses_mesh_stock
            else feature_pipeline.detect_morphology(
                pipeline.base.principal_inertia, pipeline.base.radial_section_cv
            )
        )
        rotational = morphology == feature_pipeline.MORPHOLOGY_TURNING
        stock_options: tuple[geometry.RoundStock, ...] = ()
        round_stock = None
        if request.uses_mesh_stock:
            stock_options, round_stock = await self._mesh_round_stock(
                request, pipeline.base, rotational
            )
        # declare=EXISTING/PROFILE_ZONE: фича уже в геометрии — её металл
        # исключается из базового съёма (переход считает сама фича/зона),
        # иначе двойной счёт: база по фрезерной Q + сверление по подаче
        v_declared = sum(
            pipeline.cuts[feature.feature_id].v_cut_mm3
            for feature in csg
            if feature.declare == "EXISTING" and feature.feature_id in pipeline.cuts
        ) + sum(
            zone.volume_cm3 * 1000.0 for zone in zones if zone.volume_cm3 is not None
        )
        v_base_effective = pipeline.base.volume_mm3 + v_declared
        try:
            stock = feature_pipeline.stock_metrics(
                request.blank_strategy,
                v_base_mm3=(
                    pipeline.base.volume_mm3
                    if request.blank_strategy == "REWORK_ONLY"
                    else v_base_effective
                ),
                v_final_mm3=pipeline.final.volume_mm3,
                a_base_mm2=pipeline.base.area_mm2,
                extents_mm=(
                    step.brep.extents_mm
                    if step is not None and request.plate_dimensions_mm is not None
                    else pipeline.base.extents_mm
                ),
                allowance_mm=request.allowance_mm,
                rotational=(
                    round_stock is not None if request.uses_mesh_stock else rotational
                ),
                round_stock=round_stock,
                plate_dimensions_mm=request.plate_dimensions_mm,
            )
        except ValueError as exc:
            raise CalculationDataError(str(exc)) from exc
        # BAR-конверт вокруг криво ориентированного тела вращения может
        # оказаться меньше базы (ось ожидается вдоль Z) — только для BAR
        if (
            request.blank_strategy == "BAR_OR_PLATE"
            and stock.v_gross_mm3 < pipeline.base.volume_mm3
        ):
            raise CalculationDataError(
                "Заготовка меньше базовой модели (v_gross < v_base): ось тела "
                "вращения ожидается вдоль Z — переориентируйте модель "
                "или увеличьте allowance_mm"
            )
        active_csg = tuple(
            feature
            for feature in csg
            if pipeline.cuts[feature.feature_id].v_cut_mm3 > 0
        )
        setups = feature_pipeline.setup_analysis(active_csg)
        a_inner = feature_pipeline.bores_inner_area_mm2(pipeline.cuts, csg, tags)
        inputs = ModelCostingInputs(
            v_base_mm3=pipeline.base.volume_mm3,
            a_base_mm2=pipeline.base.area_mm2,
            v_final_mm3=pipeline.final.volume_mm3,
            a_final_mm2=pipeline.final.area_mm2,
            stock=stock,
            cuts=pipeline.cuts,
            a_inner_mm2=a_inner,
            morphology=morphology,
            setups=setups.required_setups_count,
            requires_5axis=setups.requires_5axis,
        )
        codes = feature_pipeline.model_operation_codes(
            morphology, feature_pipeline.axial_bore_present(active_csg, tags)
        )
        if (
            morphology == feature_pipeline.MORPHOLOGY_MILLING
            and stock.box_mm is not None
            and all(
                isinstance(feature, (HoleArrayFeature, RectPocketFeature))
                for feature in request.features
            )
        ):
            inputs, route = await self._prismatic_inputs(
                request,
                pipeline,
                inputs,
                step_source=step_source,
                with_cut_source=with_cut_source,
            )
        else:
            if request.step_hole_review is not None:
                raise CalculationDataError(
                    "Для выбора способа обработки нужен фрезерный маршрут по плите."
                )
            inputs, route = await self._gear_inputs(
                request, pipeline, inputs, with_cut_source=with_cut_source
            )
        threads = (
            await asyncio.to_thread(solidcraft.stored_threads, request.model_stl_id)
            if request.model_stl_id is not None
            else ()
        )
        if threads:
            if route is None:
                route = await asyncio.to_thread(
                    mesh_route.suggest_route,
                    pipeline.base_stl,
                    pipeline.base,
                    declarations=request.route_declarations,
                    round_stock=round_stock if rotational else None,
                    threads=threads,
                    default_pressure_angle_deg=await self._gear_pressure_angle(),
                )
            else:
                route = mesh_route.append_unresolved_threads(route, threads)
            assert route is not None
            setups_from_route = len(
                {
                    step.setup_number
                    for step in route.features
                    if step.operation_code == "facing"
                }
            )
            inputs = replace(
                inputs,
                route_zones=(
                    *inputs.route_zones,
                    *mesh_route.turning_zones(route, request.material.iso_group),
                ),
                setups=max(inputs.setups, setups_from_route),
            )
        review = []
        is_gear = route is not None and route.gear is not None
        if (
            request.route_declarations
            and request.route_declarations.gear
            and not is_gear
        ):
            review.append("Сведения о венце нужно подтвердить по геометрии модели.")
        if rotational and pipeline.base.radial_section_cv is None and not is_gear:
            review.append(
                "Главная ось детали определена по косвенным признакам. "
                "Подтвердите токарный маршрут."
            )
        if pipeline.base.inclined_rotational_axis:
            review.append(
                "Ось вращения наклонена. Совместите ось детали с осью модели "
                "и повторите расчёт."
            )
        if (
            morphology == feature_pipeline.MORPHOLOGY_MILLING
            and stock.round_stock is not None
        ):
            review.append(
                "Для фрезерной детали из круга требуется подтвердить "
                "установы и съём по зонам."
            )
        recognition = None
        step_residual_review = None
        if request.model_stl_id is not None and (step is not None or threads):
            recognition_route = route
            if recognition_route is None and request.plate_dimensions_mm is None:
                recognition_route = await asyncio.to_thread(
                    mesh_route.suggest_route,
                    pipeline.base_stl,
                    pipeline.base,
                    declarations=request.route_declarations,
                    round_stock=round_stock if rotational else None,
                    default_pressure_angle_deg=await self._gear_pressure_angle(),
                )
            recognition = recognize_part(
                request.model_stl_id,
                pipeline.base_stl,
                pipeline.base,
                recognition_route,
                step=step,
                plate_dimensions_mm=request.plate_dimensions_mm,
            )
            step_residual_review = residual_review(request, recognition, route)
            if step_residual_review is not None and step_residual_review.decision:
                assert route is not None
                recognition = apply_residual_decision(recognition, route)
                inputs = replace(
                    inputs,
                    route_zones=tuple(
                        zone
                        for zone in inputs.route_zones
                        if not (
                            zone.code == "PRISMATIC_REVIEW"
                            and zone.step_ids == (REVIEW_STEP,)
                            and zone.area_mm2 == 0
                        )
                    ),
                )
            review.extend(recognition.review_reasons)
        tool_access = None
        if request.step_tool_access is not None:
            if request.features:
                tool_access = ToolAccessReport(
                    status="incomplete",
                    detail="Для проверки доступа нужен STEP без наложенных элементов.",
                )
            else:
                tool_access = await check_step_tool_access(
                    request.step_tool_access, recognition if route is not None else None
                )
            review.extend(tool_access_review_reasons(tool_access))
        review.extend(template_review)
        review.extend(_uncovered_template_reasons(template_matches, inputs.route_zones))
        return ModelPricingInputs(
            inputs,
            codes,
            stock_options,
            route,
            tuple(review),
            recognition,
            step_residual_review,
            tool_access,
            template_matches,
            tuple(notes),
        )

    async def _prismatic_inputs(
        self,
        request: CalculateRequestDTO,
        pipeline: model_pipeline.ModelPipelineResult,
        inputs: ModelCostingInputs,
        *,
        step_source: RecognitionSource | None,
        with_cut_source: bool,
    ) -> tuple[ModelCostingInputs, mesh_route.SuggestedRouteDTO | None]:
        stock = inputs.stock.box_mm
        assert stock is not None
        revision = None
        if request.model_stl_id is not None:
            with suppress(FileNotFoundError):
                revision = await asyncio.to_thread(
                    solidcraft.load_revision, request.model_stl_id
                )
        analysis = await asyncio.to_thread(
            mesh_route.analyze_prismatic,
            pipeline.base_stl,
            pipeline.base,
            stock,
            solidcraft.prismatic_axes(revision),
        )
        if request.step_hole_review is not None and step_source is not None:
            try:
                analysis = await asyncio.to_thread(
                    mesh_route.apply_step_hole_choices,
                    analysis,
                    pipeline.base_stl,
                    step_source,
                    request.step_hole_review.choices,
                )
            except ValueError as exc:
                raise CalculationDataError(str(exc)) from exc
        if analysis is None or analysis.balance is None:
            unresolved = RouteCostZone(
                "PRISMATIC_REVIEW",
                "Детализация обработки",
                0.0,
                0.0,
                0,
                "Проверьте геометрию и расчёт съёма по зонам.",
            )
            return (
                replace(inputs, route_zones=(unresolved,)),
                (
                    mesh_route.route_to_dto(
                        analysis.plan,
                        stl=pipeline.base_stl if with_cut_source else None,
                        step_source=step_source,
                    )
                    if analysis is not None
                    else None
                ),
            )
        return (
            replace(
                inputs,
                face_step_ids=analysis.face_step_ids,
                route_zones=analysis.zones,
                setups=max(step.setup_number for step in analysis.plan.features),
            ),
            mesh_route.route_to_dto(
                analysis.plan,
                analysis.balance,
                stl=pipeline.base_stl if with_cut_source else None,
                step_source=step_source,
            ),
        )

    async def _gear_pressure_angle(self) -> float:
        """Угол профиля венца по умолчанию: коэффициент НСИ
        GEAR_PRESSURE_ANGLE/DEFAULT, строки нет — 20° исходного контура."""
        value = await nsi_cached_async(
            ("coef", "GEAR_PRESSURE_ANGLE", "DEFAULT"),
            partial(
                self._uow.coefficients.get_multiplier,
                CoefficientType.GEAR_PRESSURE_ANGLE,
                "DEFAULT",
            ),
        )
        return (
            value if value is not None else axial_route.DEFAULT_GEAR_PRESSURE_ANGLE_DEG
        )

    async def _gear_inputs(
        self,
        request: CalculateRequestDTO,
        pipeline: model_pipeline.ModelPipelineResult,
        inputs: ModelCostingInputs,
        *,
        with_cut_source: bool,
    ) -> tuple[ModelCostingInputs, mesh_route.SuggestedRouteDTO | None]:
        if not request.uses_mesh_stock:
            return inputs, None
        stock = inputs.stock.round_stock
        can_price = (
            stock is not None
            and not pipeline.cuts
            and not any(
                feature.type in ("PROFILE_ZONE", "SURFACE_TAG")
                for feature in request.features
            )
        )
        analysis = await asyncio.to_thread(
            mesh_route.analyze_gear,
            pipeline.base_stl,
            pipeline.base,
            stock if can_price else None,
        )
        if analysis is None:
            return inputs, None
        if not can_price:
            unresolved = RouteCostZone(
                mesh_route.GEAR_COST_CODE,
                "Зубонарезание",
                0.0,
                0.0,
                1,
                "Для этой заготовки или наложенных операций требуется "
                "уточнить маршрут зубонарезания.",
            )
            return replace(inputs, route_zones=(unresolved,)), None

        assert stock is not None
        declarations = request.route_declarations
        if request.model_stl_id is not None:
            _, declarations = await asyncio.to_thread(
                solidcraft.load_stl_revision,
                request.model_stl_id,
                pipeline.base_stl,
                pipeline.base,
                declarations,
            )
        plan = axial_route.build_axial_route(
            analysis.geometry,
            pipeline.base.volume_mm3,
            scad_code=request.scad_code,
            declarations=declarations,
            round_stock=stock,
            default_pressure_angle_deg=await self._gear_pressure_angle(),
        )
        assert plan.gear is not None
        zones = analysis.zones
        if plan.gear.module_mm is None or plan.gear.pressure_angle_deg is None:
            zones = tuple(
                (
                    replace(
                        zone, pending_reason="Подтвердите модуль и угол профиля венца."
                    )
                    if zone.code == mesh_route.GEAR_COST_CODE
                    else zone
                )
                for zone in zones
            )
        return (
            replace(
                inputs,
                route_zones=zones,
                setups=max(inputs.setups, analysis.turning_setups),
                unallocated_volume_mm3=(
                    inputs.stock.v_removed_base_mm3 if analysis.balance is None else 0.0
                ),
            ),
            mesh_route.route_to_dto(
                plan,
                analysis.balance,
                analysis.axis,
                stl=pipeline.base_stl if with_cut_source else None,
            ),
        )

    @staticmethod
    async def _mesh_morphology(mesh: scad_metrics.MeshMeasurements, stl: bytes) -> str:
        morphology = feature_pipeline.detect_morphology(
            mesh.principal_inertia, mesh.radial_section_cv
        )
        if morphology == feature_pipeline.MORPHOLOGY_TURNING:
            return morphology
        gear = await asyncio.to_thread(mesh_route.analyze_gear, stl, mesh, None)
        return feature_pipeline.MORPHOLOGY_TURNING if gear is not None else morphology

    async def _model_rates(
        self, request: CalculateRequestDTO, prepared: ModelPricingInputs
    ) -> MasterDataRates:
        resources: dict[str, list[ResourceCandidate | None]] = {}
        if prepared.route is not None:
            mesh_route.assign_equipment(
                prepared.route,
                await self._route_capabilities(),
                request.material.iso_group,
            )
            by_id = {step.feature_id: step for step in prepared.route.features}
            covered: set[str] = set()
            for zone in prepared.costing.route_zones:
                covered.update(zone.step_ids)
                if (
                    zone.pending_reason is None
                    and zone.step_ids
                    and not (zone.shares_setup and zone.norm_time_source is not None)
                ):
                    resources[zone.code] = [
                        by_id[step_id].assigned_resource if step_id in by_id else None
                        for step_id in zone.step_ids
                    ]
            for step in prepared.route.features:
                if step.requirements is None or step.feature_id in covered:
                    continue
                code = (
                    prepared.codes[1]
                    if prepared.codes[1] and step.requirements.process == "boring"
                    else prepared.codes[0]
                )
                resources.setdefault(code, []).append(step.assigned_resource)
        elif prepared.costing.requires_5axis:
            stock = prepared.costing.stock.box_mm
            selected = None
            if stock is not None:
                _, side, length = sorted(stock)
                assessment = assess_operation(
                    OperationRequirements(
                        "milling",
                        math.hypot(side, length),
                        length,
                        stock_size_mm=stock,
                        min_axes=5,
                    ),
                    await self._route_capabilities(),
                    request.material.iso_group,
                )
                selected = min(
                    (
                        item
                        for item in assessment.candidates
                        if item.machine_rate_per_min
                    ),
                    key=lambda item: (
                        item.machine_rate_per_min or Decimal(0),
                        item.center_code,
                    ),
                    default=None,
                )
            resources[prepared.codes[0]] = [selected]
        rates = await self._assemble_rates(
            request,
            *prepared.codes,
            route_zones=prepared.costing.route_zones,
            resources=resources,
        )
        return replace(
            rates,
            missing_normatives=(*rates.missing_normatives, *prepared.review_reasons),
        )

    async def _calculate_model(
        self, request: CalculateRequestDTO
    ) -> tuple[CalculationResultDTO, ModelPricingSnapshot]:
        prepared = await self._model_inputs(request)
        rates = await self._model_rates(request, prepared)
        result = self._run_model(request, rates, prepared.costing)
        _attach_template_matches(result, prepared)
        if prepared.route is not None:
            route = prepared.route
            for operation in result.operations:
                if operation.phase in {"main", "inner"} and route.gear is not None:
                    processes = (
                        {"boring"}
                        if operation.phase == "inner"
                        else {"turning", "face_recess"}
                    )
                    if prepared.codes[1] is None:
                        processes.add("boring")
                    operation.route_step_ids = [
                        step.feature_id
                        for step in route.features
                        if step.feature_id
                        and step.requirements
                        and step.requirements.process in processes
                    ] or None
            if result.report is None:
                result.report = CalculationReportDTO(schema_version=1)
            result.report.mesh_route = route.model_dump(mode="json")
            self._note_attributed_residual(route, result)
        elif prepared.costing.cuts:
            if result.report is None:
                result.report = CalculationReportDTO(schema_version=1)
            result.report.route_ledger = build_route_ledger(
                result, request, prepared.costing
            )
        if prepared.recognition is not None:
            if result.report is None:
                result.report = CalculationReportDTO(schema_version=1)
            result.report.recognition = prepared.recognition
            result.report.step_residual_review = prepared.step_residual_review
        if prepared.step_tool_access is not None:
            if result.report is None:
                result.report = CalculationReportDTO(schema_version=1)
            result.report.step_tool_access = prepared.step_tool_access
        if request.setup_reference is not None:
            if result.report is None:
                result.report = CalculationReportDTO(schema_version=1)
            result.report.setup_reference = evaluate_setup_reference(
                request.setup_reference,
                prepared.recognition if prepared.route is not None else None,
                prepared.costing.stock.box_mm,
            )
        await self._add_mesh_stock_comparison(
            request, result, prepared.stock_options, prepared.costing.stock.round_stock
        )
        return result, ModelPricingSnapshot(rates=rates, model=prepared.costing)

    @staticmethod
    def _note_attributed_residual(
        route: mesh_route.SuggestedRouteDTO, result: CalculationResultDTO
    ) -> None:
        """Заметный остаток, снятый главной операцией, показывают в отчёте.

        Он не блокирует цену, но технолог должен видеть допущение расчёта.
        """
        balance = route.chip_volume_balance
        if (
            balance is None
            or not balance.accessible_residual_mm3
            or balance.exact_removed_mm3 <= 0
        ):
            return
        share = balance.accessible_residual_mm3 / balance.exact_removed_mm3 * 100
        if share > volume_guard.RESIDUAL_TARGET_PCT:
            volume = balance.accessible_residual_mm3 / 1000
            result.warnings = list(
                dict.fromkeys(
                    [
                        *result.warnings,
                        f"Остаток съёма {volume:.1f} см³ ({share:.1f}% съёма) "
                        "доступен по осям заготовки и отнесён к черновой операции "
                        "главной плоскости.",
                    ]
                )
            )

    async def _ladder_model(
        self, request: CalculateRequestDTO, selection: CalculationSelectionDTO
    ) -> list[BatchPriceDTO]:
        prepared = await self._model_inputs(request)
        if prepared.recognition is not None:
            selection = selection.model_copy(update={"geometry_source": "step"})
        rates = await self._model_rates(request, prepared)
        batches = sorted({*LADDER_BATCHES, request.batch_size})
        rows: list[BatchPriceDTO] = []
        for batch in batches:
            result = self._run_model(
                request.model_copy(update={"batch_size": batch}),
                rates,
                prepared.costing,
            )
            rows.append(self._batch_price(request, selection, batch, result))
        return rows

    async def _scad_geometry(
        self, request: CalculateRequestDTO, *, with_stock_comparison: bool = False
    ) -> ScadGeometry | None:
        """SCAD-режим: сетка пользователя подменяет аналитическую геометрию."""
        if not request.scad_code:
            return None
        if not settings.openscad_enabled:
            raise CalculationDataError("OpenSCAD отключён. Расчёт модели недоступен.")
        try:
            compiled, mesh = await scad_compiler.compile_and_measure(request.scad_code)
        except scad_compiler.ScadUnavailableError as exc:
            raise CalculationDataError(str(exc)) from exc
        except scad_compiler.ScadCompileError as exc:
            raise CalculationDataError(str(exc)) from exc
        if request.uses_mesh_stock:
            morphology = await self._mesh_morphology(mesh, compiled.stl_bytes)
            rotational = morphology == feature_pipeline.MORPHOLOGY_TURNING
            options, stock = await self._mesh_round_stock(request, mesh, rotational)
            box = (
                None
                if stock is not None
                else geometry.stock_box_dimensions(
                    mesh.extents_mm, request.allowance_mm
                )
            )
            try:
                metrics = scad_metrics.build_geometry_override(
                    request, mesh, stock, box
                )
            except ValueError as exc:
                raise CalculationDataError(str(exc)) from exc
            return ScadGeometry(
                metrics,
                mesh,
                compiled.stl_bytes,
                options,
                stock_box_mm=box,
                morphology=morphology,
            )
        options = await self._shaft_stock_options(request, mesh, with_stock_comparison)
        selected = options[0] if options else None
        procurement_terms = None
        if request.stock_assortment_id is not None:
            selected = next(
                (
                    row
                    for row in options
                    if row.assortment_id == request.stock_assortment_id
                ),
                None,
            )
            if selected is None:
                raise CalculationDataError(
                    "Выбранный круг недоступен для этого материала и габаритов детали. "
                    "Выберите другой вариант заготовки."
                )
            assert request.material_id is not None
            assortment = await self._uow.materials.get_round_assortment(
                request.material_id, request.stock_assortment_id
            )
            if assortment is not None and assortment.procurement is not None:
                procurement_terms = StockProcurementTermsDTO.model_validate(
                    assortment.procurement
                )
            if request.stock_purchase is not None:
                if procurement_terms is None:
                    raise CalculationDataError(
                        "Предложения по закупке этого круга больше недоступны."
                    )
                kerf = (
                    float(procurement_terms.saw_kerf_mm)
                    if request.stock_purchase.mode == "bar"
                    else 0.0
                )
                selected = replace(selected, saw_kerf_mm=kerf)
                options = tuple(replace(row, saw_kerf_mm=kerf) for row in options)
        try:
            metrics = scad_metrics.build_geometry_override(request, mesh, selected)
        except ValueError as exc:
            raise CalculationDataError(str(exc)) from exc
        return ScadGeometry(
            metrics, mesh, compiled.stl_bytes, options, procurement_terms
        )

    @staticmethod
    def _procurement_report(
        request: CalculateRequestDTO,
        stock: geometry.RoundStock | None,
        terms: StockProcurementTermsDTO | None,
        policy: CostPolicyVersionDTO | None,
    ) -> StockProcurementReportDTO | None:
        if stock is None or terms is None:
            return None
        return plan_stock_procurement(
            stock,
            terms,
            request.stock_purchase,
            batch_size=request.batch_size,
            density=request.material.density_g_cm3,
            material_rate=request.material.cost_per_kg,
            round_money=CostLedger(request.batch_size, policy).round_batch_money,
        )

    async def _shaft_stock_options(
        self,
        request: CalculateRequestDTO,
        mesh: scad_metrics.MeshMeasurements,
        compare: bool,
    ) -> tuple[geometry.RoundStock, ...]:
        material_id = request.material_id
        if (
            not isinstance(request.base_template, T1Template)
            or request.features
            or request.blank_strategy != "BAR_OR_PLATE"
            or not mesh.valid_for_calculation
        ):
            return ()
        axis = {"x": 0, "y": 1, "z": 2}[
            geometry.rotation_axis_by_extents(mesh.extents_mm)
        ]
        diameter = max(v for index, v in enumerate(mesh.extents_mm) if index != axis)
        length = mesh.extents_mm[axis]
        automatic = geometry.select_round_stock(diameter, length)
        if material_id is None or (not compare and request.stock_assortment_id is None):
            return (automatic,)
        required = diameter + geometry.blank_machining_allowance_mm(diameter)
        if compare:
            if await self._uow.materials.get(material_id) is None:
                raise CalculationDataError("Материал сортамента не найден в НСИ.")
            rows = await self._uow.materials.list_round_assortment(material_id)
        else:
            assert request.stock_assortment_id is not None
            row = await self._uow.materials.get_round_assortment(
                material_id, request.stock_assortment_id
            )
            rows = (row,) if row is not None else ()
        return (
            automatic,
            *(
                geometry.RoundStock(
                    float(row.size_mm),
                    length,
                    assortment_id=row.id,
                    standard=row.standard,
                )
                for row in rows
                if float(row.size_mm) >= required
            ),
        )

    async def _mesh_round_stock(
        self,
        request: CalculateRequestDTO,
        mesh: scad_metrics.MeshMeasurements,
        rotational: bool,
    ) -> tuple[tuple[geometry.RoundStock, ...], geometry.RoundStock | None]:
        use_round = request.blank_shape == "ROUND" or (
            request.blank_shape in (None, "AUTO") and rotational
        )
        if not use_round:
            if request.stock_assortment_id is not None:
                raise CalculationDataError(
                    "Для выбранной модели нужна круглая заготовка."
                )
            return (), None

        diameter, length = geometry.round_mesh_dimensions(
            mesh.extents_mm,
            mesh.enclosing_diameters_mm,
            mesh.rotation_axis if rotational else None,
        )
        allowance = 2.0 * request.allowance_mm
        required = diameter + allowance
        automatic = geometry.RoundStock(
            geometry.standard_stock_diameter_mm(
                required, geometry.HOT_ROLLED_ROUND_DIAMETERS_MM
            ),
            length,
            facing_allowance_mm=allowance,
        )
        material_id = request.material_id
        if material_id is None:
            return (automatic,), automatic
        if await self._uow.materials.get(material_id) is None:
            raise CalculationDataError("Материал сортамента не найден в НСИ.")
        rows = await self._uow.materials.list_round_assortment(material_id)
        catalogue = tuple(
            geometry.RoundStock(
                float(row.size_mm),
                length,
                facing_allowance_mm=allowance,
                assortment_id=row.id,
                standard=row.standard,
            )
            for row in rows
            if float(row.size_mm) >= required
        )
        options = catalogue or (automatic,)
        if request.stock_assortment_id is None:
            return options, options[0]
        selected = next(
            (
                row
                for row in catalogue
                if row.assortment_id == request.stock_assortment_id
            ),
            None,
        )
        if selected is None:
            raise CalculationDataError(
                "Выбранный круг недоступен для этого материала и габаритов детали."
            )
        return options, selected

    async def _add_mesh_stock_comparison(
        self,
        request: CalculateRequestDTO,
        result: CalculationResultDTO,
        options: tuple[geometry.RoundStock, ...],
        selected: geometry.RoundStock | None,
    ) -> None:
        if selected is None or request.material_id is None:
            return
        comparison = compare_stocks(
            request,
            options,
            selected,
            result.v_net_cm3 * 1000.0,
            await self._route_capabilities(),
            None,
        )
        if result.report is None:
            result.report = CalculationReportDTO(schema_version=1)
        result.report.stock_comparison = comparison

    async def _route_capabilities(self) -> list[CenterCapability]:
        return await nsi_cached_async(
            ("route_capabilities",), MasterDataService(self._uow).route_capabilities
        )

    async def _evaluate_stock_variants(
        self,
        request: CalculateRequestDTO,
        result: CalculationResultDTO,
        pricing: (
            IntegralPricingSnapshot | ModelPricingSnapshot | SeparatePricingSnapshot
        ),
    ) -> None:
        assert result.report is not None and result.report.stock_comparison is not None
        comparison = result.report.stock_comparison
        full_costs: list[StockVariantDTO] = []
        planning_start = datetime.now(UTC)
        for variant in comparison.variants:
            if variant.applicability != "compatible":
                continue
            if variant.stock.variant_id == comparison.selected_variant_id:
                candidate = result
                separate = (
                    pricing if isinstance(pricing, SeparatePricingSnapshot) else None
                )
            else:
                alternative = request.model_copy(
                    update={
                        "stock_assortment_id": variant.assortment_id,
                        "stock_purchase": None,
                        "shaft_route_edit": None,
                    }
                )
                try:
                    candidate, separate = await self._price_stock_variant(alternative)
                except CalculationDataError:
                    variant.notes.append(
                        "Полную смету для этого круга построить не удалось."
                    )
                    continue
            if candidate.price_per_part is None:
                variant.notes.append(
                    "Для полной сметы требуются подтверждённые нормативы."
                )
                continue
            variant.production_cost_batch = candidate.production_cost_batch
            variant.estimated_working_days = candidate.production_cycle_working_days
            if candidate.report is not None and candidate.report.stock_procurement:
                variant.stock_purchase = candidate.report.stock_procurement.selected
            if separate is not None:
                self._attach_stock_calendar(
                    request.batch_size, variant, candidate, separate, planning_start
                )
            if (
                variant.assortment_id is not None
                and variant.production_cost_batch is not None
            ):
                full_costs.append(variant)

        with_calendar = [row for row in full_costs if row.machining_ends_at is not None]
        if with_calendar:
            best = min(
                with_calendar,
                key=lambda row: (
                    row.production_cost_batch,
                    row.machining_ends_at,
                    row.stock.variant_id,
                ),
            )
            comparison.recommendation_basis = "calendar"
        elif full_costs:
            best = min(
                full_costs,
                key=lambda row: (
                    row.production_cost_batch,
                    row.estimated_working_days or float("inf"),
                    row.stock.variant_id,
                ),
            )
            comparison.recommendation_basis = "production"
        else:
            return
        comparison.recommended_variant_id = best.stock.variant_id

    async def _price_stock_variant(
        self, request: CalculateRequestDTO
    ) -> tuple[CalculationResultDTO, SeparatePricingSnapshot | None]:
        selection = self._select_calculation(request)
        separate = None
        if request.calculation_mode == "separate":
            scad = await self._scad_geometry(request)
            inputs = await self._separate_inputs(request, scad, with_cut_source=False)
            result = self._run_separate(request, inputs)
            assert result.report is not None
            offers = result.report.stock_procurement
            if offers is not None:
                best_cost = None
                for offer in offers.variants:
                    if offer.total_cost is None:
                        continue
                    purchase = request.model_copy(
                        update={"stock_purchase": offer.selection}
                    )
                    purchase_inputs = await self._separate_inputs(
                        purchase,
                        await self._scad_geometry(purchase),
                        with_cut_source=False,
                    )
                    candidate = self._run_separate(purchase, purchase_inputs)
                    cost = candidate.production_cost_batch
                    if cost is not None and (best_cost is None or cost < best_cost):
                        best_cost = cost
                        result, inputs = candidate, purchase_inputs
            period = calendar_period(request.capacity_horizon_days)
            separate = SeparatePricingSnapshot(
                inputs=inputs,
                funds={},
                calendar_period=period,
                calendar_entries=await ResourceCalendarService(
                    self._uow
                ).read_for_route(inputs.center_ids, period),
            )
        elif selection.geometry_method == "model":
            prepared = await self._model_inputs(request, with_cut_source=False)
            rates = await self._model_rates(request, prepared)
            result = self._run_model(request, rates, prepared.costing)
        else:
            scad = await self._scad_geometry(request)
            rates, _shaft = await self._build_rates(
                request, scad, with_cut_source=False
            )
            result = self._run_scad(request, rates, scad)
        self._apply_selection(request, selection, result)
        return result, separate

    @staticmethod
    def _attach_stock_calendar(
        batch_size: int,
        variant: StockVariantDTO,
        result: CalculationResultDTO,
        pricing: SeparatePricingSnapshot,
        earliest_start: datetime,
    ) -> None:
        assert result.report is not None and result.report.separate_cost is not None
        shaft = result.report.stepped_shaft
        assert shaft is not None
        steps = result.report.separate_cost.time
        codes = set(pricing.inputs.center_ids)
        period = pricing.calendar_period
        if earliest_start >= period.ends_at:
            return
        if earliest_start > period.starts_at:
            period = period.model_copy(update={"starts_at": earliest_start})
        setups, issue = plan_machine_setups(
            shaft.steps,
            steps,
            batch_size,
            period,
            {code: pricing.calendar_entries.get(code, []) for code in codes},
            Decimal(str(aps.INTER_OPERATION_MINUTES)),
        )
        if setups and issue is None:
            variant.machining_ends_at = setups[-1].ends_at
        elif issue is not None:
            variant.notes.append(issue.message)

    async def _shaft_details(
        self,
        request: CalculateRequestDTO,
        scad: ScadGeometry,
        turning_norm_code: str,
        turning_group: str,
        estimate_setup_count: int | None = None,
        *,
        with_cut_source: bool = True,
    ) -> SteppedShaftReportDTO | None:
        stock = scad.metrics.round_stock
        if stock is None:
            return None
        edit = request.shaft_route_edit
        step_edits = (
            tuple((step.step_id, step.setup_number) for step in edit.steps)
            if edit is not None
            else None
        )
        try:
            shaft = await asyncio.to_thread(
                analyze_stepped_shaft, scad.stl_bytes, scad.mesh, stock, step_edits
            )
            if shaft is None:
                if request.stock_assortment_id is not None:
                    raise ValueError(
                        "Выбор круга из НСИ требует распознанного маршрута "
                        "простого ступенчатого вала."
                    )
                if edit is not None:
                    raise ValueError(
                        "Модель изменилась. Сбросьте правки маршрута "
                        "и повторите расчёт."
                    )
                return None
            capabilities = await self._route_capabilities()
            shaft_report = build_shaft_report(
                shaft,
                stock,
                density_g_cm3=float(request.material.density_g_cm3),
                turning_norm_code=turning_norm_code,
                turning_group=turning_group,
                estimate_setup_count=estimate_setup_count,
                capabilities=capabilities,
                setup_resources=edit.setup_resources if edit is not None else {},
                prefer_rate=request.calculation_mode == "integral",
                material_iso_group=request.material.iso_group,
            )
            shaft_report.mesh_sha256 = hashlib.sha256(scad.stl_bytes).hexdigest()
            if with_cut_source and shaft_report.allocated_removed_mm3 is not None:
                shaft_report.cut_ref = mesh_route.register_cut_source(
                    scad.stl_bytes, shaft.plan, shaft.axis_rotation, shaft.balance
                )
            return shaft_report
        except ValueError as exc:
            raise CalculationDataError(str(exc)) from exc

    async def _separate_inputs(
        self,
        request: CalculateRequestDTO,
        scad: ScadGeometry | None,
        *,
        with_cut_source: bool = True,
    ) -> SeparateCostInputs:
        code = TEMPLATE_OPERATION["T1_STEPPED_SHAFT"]
        operation = await self._uow.operations.get_by_code(code)
        group = operation.work_center_group if operation else ""
        shaft = (
            await self._shaft_details(
                request, scad, code, group, with_cut_source=with_cut_source
            )
            if scad
            else None
        )
        if shaft is None or scad is None:
            raise CalculationDataError(
                "Раздельный расчёт требует распознанного маршрута простого "
                "ступенчатого вала из круга."
            )
        material = {
            key: format(value.normalize(), "f") if isinstance(value, Decimal) else value
            for key, value in request.material.model_dump(
                exclude={"cost_per_kg", "scrap_price_per_kg"}
            ).items()
        }
        route_data = {
            "mesh": hashlib.sha256(scad.stl_bytes).hexdigest(),
            "stock": shaft.stock.variant_id,
            "material": material,
            "ra": request.surface_roughness_ra,
            "steps": [
                (
                    step.step_id,
                    step.setup_number,
                    (
                        step.assigned_resource.center_code
                        if step.assigned_resource
                        else None
                    ),
                    (
                        step.assigned_resource.workholding
                        if step.assigned_resource
                        else None
                    ),
                )
                for step in shaft.steps
            ],
        }
        if request.stock_assortment_id is not None:
            route_data["stock_geometry"] = shaft.stock.model_dump(mode="json")
        legacy_route_key = hashlib.sha256(
            json.dumps(route_data, sort_keys=True).encode("utf-8")
        ).hexdigest()
        route_data["mesh"] = shaft.route_geometry_key
        route_key = hashlib.sha256(
            json.dumps(route_data, sort_keys=True).encode("utf-8")
        ).hexdigest()
        policy_service = CostPolicyService(self._uow)
        policy = await policy_service.get_policy(request.cost_policy_version)
        norms = await policy_service.get_norms(route_key)
        if norms is None:
            norms = await policy_service.get_norms(legacy_route_key)
            if norms is not None:
                route_key = legacy_route_key
        if norms is not None:
            for step in shaft.steps:
                norm = norms.steps.get(step.step_id)
                if norm is not None and norm.cutting_mode is not None:
                    step.cutting_mode_check = check_turning_cutting_mode(
                        step, norm.cutting_mode, norm.trajectory
                    )
        codes = {
            step.assigned_resource.center_code
            for step in shaft.steps
            if step.assigned_resource is not None
        }
        centers = await self._uow.work_centers.get_active_by_codes(codes)
        profiles = {
            center.code: SplitCenterProfileDTO.model_validate(center.split_cost_profile)
            for center in centers
            if center.split_cost_profile is not None
        }
        basket_codes = (
            {
                norm.tool_basket_code
                for norm in norms.steps.values()
                if norm.tool_basket_code is not None
            }
            if norms
            else set()
        )
        baskets = {}
        basket_items = {}
        for basket_code in sorted(basket_codes - {TOOL_REGISTRY_CODE}):
            basket = await self._uow.tool_baskets.get_general_basket(
                basket_code, request.material.iso_group
            )
            if basket is not None:
                baskets[basket_code] = _to_basket_rate(basket)
                items = (
                    ToolItemDTO.model_validate(item) for item in basket.items or []
                )
                basket_items[basket_code] = {item.id: item for item in items}
        return SeparateCostInputs(
            geometry=scad.metrics,
            shaft=shaft,
            route_key=route_key,
            policy=policy,
            norms=norms,
            profiles=profiles,
            baskets=baskets,
            basket_items=basket_items,
            auxiliary=await self._auxiliary_rates(),
            cooperation=await self._cooperation_rates(request),
            center_groups={center.code: center.group_code for center in centers},
            center_ids={center.code: center.id for center in centers},
            procurement_terms=scad.procurement_terms,
            registry_items=(
                {entry.item_id: entry for entry in await self._tool_registry()}
                if TOOL_REGISTRY_CODE in basket_codes
                else {}
            ),
            registry_uses_cutting_time=True,
        )

    def _run_separate(
        self, request: CalculateRequestDTO, inputs: SeparateCostInputs
    ) -> CalculationResultDTO:
        procurement = self._procurement_report(
            request,
            inputs.geometry.round_stock,
            inputs.procurement_terms,
            inputs.policy,
        )
        purchase = None
        if request.stock_purchase is not None:
            purchase = (
                next(
                    (
                        row
                        for row in procurement.variants
                        if row.selection == request.stock_purchase
                    ),
                    None,
                )
                if procurement is not None
                else None
            )
            if purchase is None:
                raise CalculationDataError(
                    "Выбранное предложение отсутствует в НСИ или не покрывает "
                    "длину заготовки."
                )
        try:
            report, cooperation = calculate_separate_cost(request, inputs, purchase)
        except ValueError as exc:
            raise CalculationDataError(str(exc)) from exc
        ledger = CostLedger(request.batch_size, inputs.policy)
        ledger.lines = report.lines
        shaft = inputs.shaft.model_copy(deep=True)
        norms = inputs.norms
        for step in shaft.steps:
            known = norms is not None and step.step_id in norms.steps
            step.time_status = "confirmed" if known else "missing"
            step.norm_code = f"№{norms.version}" if known and norms else None
        geo = inputs.geometry
        density = float(request.material.density_g_cm3)
        net = geo.v_net_mm3 * density / 1_000_000
        mass = machining_mass_balance(
            geo.v_net_mm3, geo.v_gross_mm3, density, geo.round_stock
        )
        if purchase is not None:
            quantity = purchase.quantity
            mass.purchased_kg = float(purchase.purchased_kg / quantity)
            mass.saw_kerf_kg = float(purchase.kerf_kg / quantity)
            mass.reusable_offcut_kg = float(purchase.reusable_kg / quantity)
            mass.scrap_offcut_kg = float(purchase.scrap_offcut_kg / quantity)
            mass.other_offcut_kg = float(
                (purchase.offcut_kg - purchase.reusable_kg - purchase.scrap_offcut_kg)
                / quantity
            )
        gross = shaft.stock.purchase.mass_kg
        stock = shaft.stock.purchase
        setup_time = sum_known(t.minutes_per_batch for t in report.time if t.is_setup)
        part_time = sum_known(
            t.minutes_per_part
            for t in report.time
            if not t.is_setup and t.setup_number is not None
        )
        time_plan = aps.plan_shaft_time(
            report.time, request.batch_size, len(cooperation)
        )
        report.time_plan = time_plan
        return CalculationResultDTO(
            v_net_cm3=round(geo.v_net_mm3 / 1000, 3),
            v_gross_cm3=round(geo.v_gross_mm3 / 1000, 3),
            v_removed_cm3=round((geo.v_gross_mm3 - geo.v_net_mm3) / 1000, 3),
            m_net_kg=round(net, 3),
            m_gross_kg=gross,
            material_cost=ledger.amount(ledger.total(MATERIAL_ARTICLES)).unit,
            production_cost_batch=report.production.batch,
            tool_cost=ledger.amount(ledger.total(("tools",))).unit,
            cooperation_cost=ledger.amount(ledger.total(("cooperation",))).unit
            or Decimal("0"),
            cooperations=cooperation,
            price_per_part=report.price.unit,
            batch_total_price=report.price.batch,
            floor_price_per_part=report.floor.unit,
            machine_time_min=float(part_time) if part_time is not None else 0,
            machine_time_per_unit_min=(
                float(part_time) if part_time is not None else None
            ),
            setup_time_min=float(setup_time) if setup_time is not None else 0,
            setup_time_total_min=float(setup_time) if setup_time is not None else None,
            setup_count=len({step.setup_number for step in shaft.steps}),
            production_cycle_working_days=time_plan.working_days if time_plan else None,
            inter_operation_hours=(
                time_plan.inter_operation_minutes / 60 if time_plan else 0
            ),
            cooperation_lead_days=time_plan.cooperation_lead_days if time_plan else 0,
            operations=self._separate_operations(report, ledger),
            standard_stock_diameter_mm=stock.diameter_mm,
            blank_length_mm=stock.length_mm,
            blank_weight_kg=gross,
            net_weight_kg=round(net, 3),
            chip_weight_kg=round(mass.chips_kg, 6),
            mass_balance=mass,
            kim=round(geo.v_net_mm3 / geo.v_gross_mm3, 3),
            missing_normatives=report.missing,
            report=CalculationReportDTO(
                schema_version=1,
                stepped_shaft=shaft,
                separate_cost=report,
                stock_procurement=procurement,
            ),
        )

    @staticmethod
    def _separate_operations(
        report: SeparateCostReportDTO,
        ledger: CostLedger,
    ) -> list[OperationBreakdownDTO]:
        rows = []
        for timing in report.time:
            if timing.is_setup or timing.minutes_per_part is None:
                continue
            charges = [line for line in report.lines if line.step_id == timing.step_id]
            cost = sum_known(
                line.amount.batch
                for line in charges
                if line.code in {"labor", "depreciation", "energy"}
            )
            tools = sum_known(
                line.amount.batch for line in charges if line.code == "tools"
            )
            unit = ledger.amount(cost).unit
            if unit is None or tools is None:
                continue
            setup = sum(
                (
                    row.minutes_per_batch or Decimal("0")
                    for row in report.time
                    if row.is_setup and row.step_id == timing.step_id
                ),
                Decimal("0"),
            )
            rows.append(
                OperationBreakdownDTO(
                    code=timing.step_id or "",
                    name=timing.title,
                    machine_time_min=float(timing.minutes_per_part),
                    setup_time_min=float(setup),
                    machine_rate_per_min=None,
                    cost=unit,
                    tool_cost=ledger.amount(tools).unit or Decimal("0"),
                )
            )
        return rows

    def _run(
        self,
        request: CalculateRequestDTO,
        rates: MasterDataRates,
        geometry_override: geometry.GeometryMetrics | None = None,
    ) -> CalculationResultDTO:
        try:
            result = FeatureCostingEngine.calculate(request, rates, geometry_override)
        except ValueError as exc:
            raise CalculationDataError(str(exc)) from exc
        return self._attach_aps(request, rates, result)

    def _run_model(
        self,
        request: CalculateRequestDTO,
        rates: MasterDataRates,
        inputs: ModelCostingInputs,
    ) -> CalculationResultDTO:
        try:
            result = FeatureCostingEngine.calculate_model(request, rates, inputs)
        except ValueError as exc:
            raise CalculationDataError(str(exc)) from exc
        if inputs.stock.round_stock is not None:
            result.round_stock = round_stock_snapshot(
                inputs.stock.round_stock, float(request.material.density_g_cm3)
            )
        elif request.uses_mesh_stock or inputs.face_step_ids:
            result.stock_box_mm = inputs.stock.box_mm
        return self._attach_aps(request, rates, result)

    def _run_scad(
        self,
        request: CalculateRequestDTO,
        rates: MasterDataRates,
        scad: ScadGeometry | None,
    ) -> CalculationResultDTO:
        result = self._run(request, rates, scad.metrics if scad else None)
        if scad is not None:
            result.detected_morphology = (
                scad.morphology
                or feature_pipeline.detect_morphology(
                    scad.mesh.principal_inertia, scad.mesh.radial_section_cv
                )
            )
        if scad is not None and request.uses_mesh_stock:
            if scad.metrics.round_stock is not None:
                result.round_stock = round_stock_snapshot(
                    scad.metrics.round_stock, float(request.material.density_g_cm3)
                )
            result.stock_box_mm = scad.stock_box_mm
        return result

    def _attach_aps(
        self,
        request: CalculateRequestDTO,
        rates: MasterDataRates,
        result: CalculationResultDTO,
    ) -> CalculationResultDTO:
        """Этап 3: производственный цикл, светофор мощности и слепок ставок.

        Чистые функции APS-календаря — в app.domain.engine.aps; здесь
        только сборка входов (маршрут, кооперация, партия) и прикрепление
        к результату аддитивными полями.
        """
        centers = dict(rates.priced_centers)
        unsupported_tolerances = [
            f"Для {code} отсутствует правило IT в НСИ. Применён базовый коэффициент."
            for code, rule, _ in rates.tolerance_rules
            if rule is None
        ]
        result.warnings = list(
            dict.fromkeys([*result.warnings, *unsupported_tolerances])
        )
        for operation in result.operations:
            if operation.code in rates.unpriced_resource_codes:
                operation.machine_rate_per_min = None
                operation.pending_reason = (
                    "Требуется совместимый ресурс с подтверждённым тарифом."
                )
                operation.charges = [
                    charge
                    for charge in operation.charges or []
                    if charge.rate_unit != "₽/мин"
                ]
            elif operation.code in centers:
                operation.priced_center_codes = list(centers[operation.code])
                for charge in operation.charges or []:
                    if charge.rate_unit == "₽/мин":
                        charge.source = "Тариф РЦ · " + ", ".join(
                            operation.priced_center_codes
                        )
        groups = {rates.main.code: rates.main.work_center_group}
        if rates.inner is not None:
            groups[rates.inner.code] = rates.inner.work_center_group
        groups.update((zone.code, zone.work_center_group) for zone in rates.zones)
        route_times = []
        stops = []
        center_groups: dict[str, str] = {}
        for operation in result.operations:
            group = groups.get(operation.code)
            resources = operation.priced_center_codes
            center = (
                resources[0] if resources and len(resources) == 1 else operation.code
            )
            if group:
                center_groups[center] = group
                stops.append(center if resources and len(resources) == 1 else group)
            route_times.append(
                ChargedTimeDTO(
                    title=operation.name,
                    center_code=center,
                    minutes_per_part=operation.charged_minutes_per_part,
                    operator_fraction=None,
                )
            )
            if operation.setup_time_min:
                route_times.append(
                    ChargedTimeDTO(
                        title=f"Наладка · {operation.name}",
                        center_code=center,
                        minutes_per_batch=Decimal(str(operation.setup_time_min)),
                        is_setup=True,
                        operator_fraction=None,
                    )
                )
        minutes = sum_known(
            row.minutes_per_part for row in route_times if not row.is_setup
        )
        setup = sum(
            (
                row.minutes_per_batch or Decimal(0)
                for row in route_times
                if row.is_setup
            ),
            Decimal(0),
        )
        transitions = sum(left != right for left, right in pairwise(stops))
        cycle = aps.estimate_production_cycle(
            machine_time_per_unit_min=float(minutes or 0),
            batch_size=request.batch_size,
            setup_time_min=float(setup),
            work_center_transitions=transitions,
            cooperation_services=len(rates.cooperation),
        )
        if rates.capacity_funds:
            if result.report is None:
                result.report = CalculationReportDTO(schema_version=1)
            result.report.capacity_load = aps.project_group_loads(
                route_times,
                request.batch_size,
                request.capacity_horizon_days,
                center_groups,
                dict(rates.capacity_funds),
            )
        zone = aps.capacity_zone(rates.capacity_utilization_percent)
        return result.model_copy(
            update={
                "production_cycle_working_days": (
                    cycle.working_days if minutes is not None else None
                ),
                "inter_operation_hours": round(cycle.inter_operation_minutes / 60.0, 2),
                "cooperation_lead_days": cycle.cooperation_lead_days,
                "capacity_zone": zone[0] if zone else None,
                "capacity_zone_title": zone[1] if zone else None,
                "rates_snapshot": self._rates_snapshot(rates, request),
            }
        )

    @staticmethod
    def _rates_snapshot(
        rates: MasterDataRates, request: CalculateRequestDTO
    ) -> dict[str, object]:
        """«Заморозка» нормативов расчёта: ставки станко-часа по операциям,
        цены материала и кооперации, коэффициенты — на момент расчёта.
        Детерминирован (без времени): дата фиксации — created_at КП."""
        machine_rates: dict[str, str] = {
            rates.main.code: str(rates.main.machine_rate_per_min)
        }
        if rates.inner is not None:
            machine_rates[rates.inner.code] = str(rates.inner.machine_rate_per_min)
        for zone in rates.zones:
            machine_rates[zone.code] = str(zone.machine_rate_per_min)
        return {
            "machine_rates_per_min": machine_rates,
            "material": {
                "iso_group": str(request.material.iso_group),
                "cost_per_kg": str(request.material.cost_per_kg),
                "scrap_price_per_kg": str(request.material.scrap_price_per_kg),
                "density_g_cm3": str(request.material.density_g_cm3),
            },
            "coefficients": {
                "kit_multiplier": rates.kit_multiplier,
                "margin_multiplier": rates.margin_multiplier,
                "setup_5axis_multiplier": rates.setup_5axis_multiplier,
                "finish_ra_multiplier": rates.finish_ra_multiplier,
            },
            "tolerance_rules": [
                {"requested": code, "rule": rule, "multiplier": multiplier}
                for code, rule, multiplier in rates.tolerance_rules
            ],
            "cooperation": [
                {
                    "service_id": coop.service_id,
                    "name": coop.name,
                    "unit": coop.unit,
                    "price_per_unit": str(coop.price_per_unit),
                }
                for coop in rates.cooperation
            ],
            "capacity_utilization_percent": rates.capacity_utilization_percent,
            "bottleneck_group": rates.bottleneck_group,
        }

    async def _build_rates(
        self,
        request: CalculateRequestDTO,
        scad: ScadGeometry | None = None,
        *,
        with_cut_source: bool = True,
    ) -> tuple[MasterDataRates, SteppedShaftReportDTO | None]:
        template = request.base_template
        if template is None:  # pragma: no cover — MODEL уходит в _calculate_model
            raise CalculationDataError("MODEL-режим не поддерживает _build_rates")
        template_type = str(template.type)
        codes: tuple[str, str | None]
        if scad is not None and scad.morphology is not None:
            codes = feature_pipeline.model_operation_codes(
                scad.morphology, template_type in INNER_OPERATION
            )
        else:
            codes = (
                TEMPLATE_OPERATION[template_type],
                INNER_OPERATION.get(template_type),
            )
        shaft = None
        route_zones: tuple[RouteCostZone, ...] = ()
        resources: dict[str, list[ResourceCandidate | None]] = {}
        if (
            scad is not None
            and not request.features
            and request.blank_strategy == "BAR_OR_PLATE"
        ):
            operation = await self._uow.operations.get_by_code(codes[0])
            shaft = await self._shaft_details(
                request,
                scad,
                codes[0],
                operation.work_center_group if operation else "",
                template_setup_count(request),
                with_cut_source=with_cut_source,
            )
            if shaft is not None:
                resources[codes[0]] = [
                    step.assigned_resource
                    for step in shaft.steps
                    if step.setup_number > 0
                ]
                saw = next(
                    (step for step in shaft.steps if step.operation_code == "sawing"),
                    None,
                )
                if saw is not None:
                    resources["SAW_CUT"] = [saw.assigned_resource]
                    route_zones = (
                        RouteCostZone(
                            "SAW_CUT",
                            "Отрезка заготовки",
                            0.0,
                            0.0,
                            1,
                            step_ids=(saw.step_id,),
                        ),
                    )
        rates = await self._assemble_rates(
            request, *codes, resources=resources, route_zones=route_zones
        )
        if scad is not None and scad.mesh.inclined_rotational_axis:
            rates = replace(
                rates,
                missing_normatives=(
                    *rates.missing_normatives,
                    "Ось вращения наклонена. Совместите ось детали с осью модели "
                    "и повторите расчёт.",
                ),
            )
        return rates, shaft

    async def _zone_rates(
        self,
        request: CalculateRequestDTO,
        route_zones: tuple[RouteCostZone, ...],
        main_rates: OperationRates,
    ) -> tuple[ZoneRate, ...]:
        """Ставки операций PROFILE_ZONE (зубья/контур) по operation_code."""
        codes = {
            feature.operation_code
            for feature in request.features
            if isinstance(feature, ProfileZoneDTO)
        }
        zones: list[ZoneRate] = []
        route_by_code = {
            zone.code: zone for zone in route_zones if zone.pending_reason is None
        }
        route_codes = set(route_by_code)
        for code in sorted(codes | route_codes):
            zone = route_by_code.get(code)
            shares_setup = zone is not None and zone.shares_setup
            is_drilling = zone is not None and bool(zone.drills)
            shares_turning_rate = (
                zone is not None and shares_setup and zone.norm_time_source is not None
            )
            rates = (
                main_rates
                if (is_drilling and shares_setup) or shares_turning_rate
                else await self._operation_rates(code)
            )
            if rates is None:
                if code not in codes:
                    continue
                raise CalculationDataError(
                    f"Операция зоны {code} не настроена "
                    "(нет Q/S или ставки группы станков)"
                )
            zones.append(
                ZoneRate(
                    code=code,
                    name=rates.name,
                    q_rough_cm3_min=rates.q_rough_cm3_min,
                    s_finish_dm2_min=rates.s_finish_dm2_min,
                    setup_time_min=rates.setup_time_min,
                    machine_rate_per_min=rates.machine_rate_per_min,
                    basket=await self._basket_for(
                        "DRILL_CNC" if code == "DRILL_CNC_PILOT" else code
                    ),
                    shares_setup=shares_setup,
                    work_center_group=rates.work_center_group,
                )
            )
        return tuple(zones)

    async def _assemble_rates(
        self,
        request: CalculateRequestDTO,
        operation_code: str,
        inner_code: str | None,
        *,
        route_zones: tuple[RouteCostZone, ...] = (),
        resources: dict[str, list[ResourceCandidate | None]] | None = None,
    ) -> MasterDataRates:
        """Сбор ставок из БД для маршрута (TEMPLATE-маппинг или морфология)."""
        main_rates = await self._operation_rates(operation_code)
        if main_rates is None:
            raise CalculationDataError(
                f"Операция {operation_code} не настроена "
                "(нет Q/S или ставки группы станков)"
            )

        inner_rates = await self._operation_rates(inner_code) if inner_code else None

        tolerances = sorted(
            {
                feature.tolerance
                for feature in request.features
                if hasattr(feature, "tolerance")
            }
        )
        resolved_tolerances = []
        if tolerances:
            rules = await nsi_cached_async(
                ("coef", "TOLERANCE"),
                partial(
                    self._uow.coefficients.multipliers_for, CoefficientType.TOLERANCE
                ),
            )
            for tolerance in tolerances:
                rule = tolerance_rule(tolerance, rules)
                multiplier = rules[rule] if rule else DEFAULT_TOLERANCE_MULTIPLIER
                resolved_tolerances.append((tolerance, rule, multiplier))
        kit = max(
            (multiplier for _, _, multiplier in resolved_tolerances),
            default=DEFAULT_TOLERANCE_MULTIPLIER,
        )

        async def _load_drilling() -> tuple[DrillingBand, ...]:
            rows = await self._uow.drilling_rates.list_all()
            return tuple(
                DrillingBand(
                    diameter_from_mm=float(row.diameter_from_mm),
                    diameter_to_mm=float(row.diameter_to_mm),
                    carbide_feed_mm_min=float(row.carbide_feed_mm_min),
                    hss_feed_mm_min=float(row.hss_feed_mm_min),
                )
                for row in rows
            )

        bands = await nsi_cached_async(("drilling_bands",), _load_drilling)

        auxiliary = await self._auxiliary_rates()
        zones = await self._zone_rates(request, route_zones, main_rates)
        registry = {entry.id: entry for entry in await self._tool_registry()}
        tool_kits: dict[str, ToolKit] = {}
        missing_resources: list[str] = []
        unpriced: set[str] = set()
        if resources:
            main_rates = _bind_resource_rate(
                main_rates, resources, missing_resources, unpriced
            )
            if inner_rates is not None:
                inner_rates = _bind_resource_rate(
                    inner_rates, resources, missing_resources, unpriced
                )
            zones = tuple(
                _bind_resource_rate(zone, resources, missing_resources, unpriced)
                for zone in zones
            )
            drill_codes = {zone.code for zone in route_zones if zone.drills}
            measured_zones = {
                zone.code: len(zone.step_amounts)
                for zone in route_zones
                if zone.step_amounts and zone.saw_area_mm2 is None
            }
            drill_kits: dict[str, tuple[ToolKit, ...]] = {}
            step_kits: dict[str, tuple[ToolKit, ...]] = {}
            for code, candidates in resources.items():
                kits = tuple(
                    (
                        tuple(registry[key] for key in candidate.tool_registry_item_ids)
                        if candidate
                        else ()
                    )
                    for candidate in candidates
                )
                if not any(kits):
                    continue
                if code in drill_codes:
                    drill_kits[code] = kits
                elif all(kit == kits[0] for kit in kits):
                    tool_kits[code] = kits[0]
                elif measured_zones.get(code) == len(kits):
                    step_kits[code] = kits
                else:
                    missing_resources.append(
                        f"{code}: требуется раздельная норма времени "
                        "для выбранных комплектов инструмента."
                    )
            zones = tuple(
                replace(
                    zone,
                    drill_kits=drill_kits.get(zone.code, ()),
                    step_kits=step_kits.get(zone.code, ()),
                )
                for zone in zones
            )

        # Динамическая маржа APS: узкое место = max(Ugroup) по всем группам
        # маршрута (главный станок + расточка). utilization в Python:
        # GENERATED-колонка в SQLite делит целочисленно.
        route_groups = {
            main_rates.work_center_group,
            *(zone.work_center_group for zone in zones if zone.work_center_group),
        }
        if inner_rates is not None:
            route_groups.add(inner_rates.work_center_group)
        utilization: float | None = None
        bottleneck_group: str | None = None
        capacity_funds = []
        for group in sorted(route_groups):

            async def _load_capacity(g: str = group) -> aps.CapacityFund | None:
                capacity = await self._uow.capacity_loads.get_by_group(g)
                if capacity is None or capacity.total_fund_minutes in (None, 0):
                    return None
                return aps.CapacityFund(
                    capacity.horizon_days,
                    capacity.total_fund_minutes,
                    capacity.scheduled_minutes,
                    capacity.last_updated,
                )

            fund = await nsi_cached_async(
                ("capacity", group), partial(_load_capacity, group)
            )
            if fund is None:
                continue
            capacity_funds.append((group, fund))
            group_utilization = float(
                fund.scheduled_minutes / fund.total_fund_minutes * 100
            )
            if utilization is None or group_utilization > utilization:
                utilization = group_utilization
                bottleneck_group = group

        # Наладка на 4/5-ю ось: коэффициент из БД (строки нет → 1.0, цены
        # не меняются молча) — применяется только при requires_5axis
        k5axis = await nsi_cached_async(
            ("coef", "SETUP_5AXIS", "DEFAULT"),
            partial(
                self._uow.coefficients.get_multiplier,
                CoefficientType.SETUP_5AXIS,
                "DEFAULT",
            ),
        )

        # Этап 2: повышающий коэффициент чистового прохода при Ra <= 1.6
        # (строки нет → 1.0 — цены не меняются молча)
        k_finish_ra = await nsi_cached_async(
            ("coef", "ROUGHNESS", "DEFAULT"),
            partial(
                self._uow.coefficients.get_multiplier,
                CoefficientType.ROUGHNESS,
                "DEFAULT",
            ),
        )

        async def _load_drill_baskets() -> tuple[ToolBasketRate, ...]:
            rows = await self._uow.tool_baskets.list_drill_baskets()
            return tuple(_to_basket_rate(row) for row in rows)

        return MasterDataRates(
            main=main_rates,
            inner=inner_rates,
            kit_multiplier=kit,
            tolerance_rules=tuple(resolved_tolerances),
            drilling_bands=bands,
            auxiliary=auxiliary,
            main_basket=await self._basket_for(main_rates.code),
            inner_basket=(
                await self._basket_for(inner_rates.code)
                if inner_rates is not None
                else None
            ),
            drill_baskets=await nsi_cached_async(
                ("drill_baskets",), _load_drill_baskets
            ),
            registry_drills=tuple(
                entry
                for entry in registry.values()
                if entry.drill_type
                and entry.stock_qty > 0
                and request.material.iso_group in (entry.iso_groups or ["P"])
            ),
            tool_kits=tuple(tool_kits.items()),
            cooperation=await self._cooperation_rates(request),
            margin_multiplier=(
                get_dynamic_margin_multiplier(utilization)
                if utilization is not None
                else 1.0
            ),
            capacity_utilization_percent=utilization,
            bottleneck_group=bottleneck_group,
            capacity_funds=tuple(capacity_funds),
            setup_5axis_multiplier=k5axis if k5axis is not None else 1.0,
            finish_ra_multiplier=k_finish_ra if k_finish_ra is not None else 1.0,
            zones=zones,
            missing_normatives=(
                *missing_resources,
                *(
                    (f"Нет норм или ставки для расточки ({inner_code}).",)
                    if inner_code is not None and inner_rates is None
                    else ()
                ),
            ),
            unpriced_resource_codes=frozenset(unpriced),
            priced_centers=tuple(
                (
                    code,
                    tuple(
                        sorted(
                            {item.center_code for item in choices if item is not None}
                        )
                    ),
                )
                for code, choices in (resources or {}).items()
                if choices and code not in unpriced
            ),
        )

    async def _auxiliary_rates(self) -> tuple[AuxiliaryRate, ...]:
        async def load() -> tuple[AuxiliaryRate, ...]:
            rows = await self._uow.auxiliary_operations.list_active()
            return tuple(
                AuxiliaryRate(
                    code=row.code,
                    name=row.name,
                    fixed_time_min=float(row.fixed_time_min),
                    rate_per_min=row.rate_per_min,
                )
                for row in rows
            )

        return await nsi_cached_async(("auxiliary",), load)
