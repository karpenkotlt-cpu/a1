from collections.abc import Sequence
from decimal import Decimal

from app.domain.dto.calculation import CalculateRequestDTO
from app.domain.dto.separate_cost import CostPolicyVersionDTO
from app.domain.dto.stock import StockApplicability, StockComparisonDTO, StockVariantDTO
from app.domain.engine.geometry import RoundStock
from app.domain.engine.process_planner import round_stock_requirements
from app.domain.engine.route_resources import CenterCapability, assess_operation
from app.domain.engine.separate_costing import CostLedger
from app.services.shaft_report import round_stock_snapshot

APPLICABILITY_ORDER = {"compatible": 0, "needs_data": 1, "incompatible": 2}


def _assess_stock(
    stock: RoundStock,
    capabilities: list[CenterCapability],
    material_iso_group: str,
) -> tuple[StockApplicability, list[str]]:
    level: StockApplicability = "compatible"
    notes = []
    for title, operation in zip(
        ("Отрезка", "Точение"), round_stock_requirements(stock), strict=True
    ):
        if operation.process == "sawing" and stock.saw_kerf_mm == 0:
            continue
        assessment = assess_operation(operation, capabilities, material_iso_group)
        if assessment.status == "incompatible":
            level = "incompatible"
        elif assessment.status == "needs_data" and level == "compatible":
            level = "needs_data"
        if assessment.reason:
            notes.append(f"{title} — {assessment.reason}")
    return level, notes


def compare_stocks(
    request: CalculateRequestDTO,
    stocks: Sequence[RoundStock],
    selected: RoundStock,
    net_volume_mm3: float,
    capabilities: list[CenterCapability],
    policy: CostPolicyVersionDTO | None,
) -> StockComparisonDTO:
    variants = []
    ledger = CostLedger(request.batch_size, policy)
    density = request.material.density_g_cm3
    kg_price = request.material.cost_per_kg
    for stock in stocks:
        volume = stock.volume_mm3(stock.purchase_length_mm)
        mass_kg = Decimal(str(volume)) * density / 1_000_000
        cost = ledger.amount(mass_kg * request.batch_size * kg_price)
        assert cost.batch is not None and cost.unit is not None
        level, notes = _assess_stock(stock, capabilities, request.material.iso_group)
        variants.append(
            StockVariantDTO(
                stock=round_stock_snapshot(stock, float(density)),
                assortment_id=stock.assortment_id,
                standard=stock.standard,
                kim=round(net_volume_mm3 / volume, 3),
                cost_per_kg=kg_price,
                purchase_cost_unit=cost.unit,
                purchase_cost_batch=cost.batch,
                applicability=level,
                notes=notes,
            )
        )
    variants.sort(
        key=lambda row: (
            APPLICABILITY_ORDER[row.applicability],
            row.purchase_cost_batch,
            -row.kim,
            row.stock.variant_id,
        )
    )
    recommended = next(
        (
            row.stock.variant_id
            for row in variants
            if row.applicability == "compatible" and row.assortment_id is not None
        ),
        None,
    )
    return StockComparisonDTO(
        selected_variant_id=selected.variant_id,
        recommended_variant_id=recommended,
        variants=variants,
    )
