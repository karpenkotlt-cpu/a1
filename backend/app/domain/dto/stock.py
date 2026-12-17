from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.domain.dto.procurement import StockPurchaseSelectionDTO
from app.domain.dto.route import RoundStockDTO

StockApplicability = Literal["compatible", "needs_data", "incompatible"]


class StockVariantDTO(BaseModel):
    stock: RoundStockDTO
    assortment_id: int | None
    standard: str | None
    kim: float
    cost_per_kg: Decimal
    purchase_cost_unit: Decimal
    purchase_cost_batch: Decimal
    applicability: StockApplicability
    notes: list[str]
    production_cost_batch: Decimal | None = None
    stock_purchase: StockPurchaseSelectionDTO | None = None
    estimated_working_days: float | None = None
    machining_ends_at: datetime | None = None


class StockComparisonDTO(BaseModel):
    selected_variant_id: str
    recommended_variant_id: str | None
    variants: list[StockVariantDTO]
    recommendation_basis: Literal["material_only", "production", "calendar"] = (
        "material_only"
    )
