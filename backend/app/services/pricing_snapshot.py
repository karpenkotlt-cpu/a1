from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.domain.dto.resource_calendar import CalendarEntryDTO, CalendarPeriodDTO
from app.domain.engine.aps import CapacityFund
from app.domain.engine.costing import MasterDataRates, ModelCostingInputs
from app.domain.engine.geometry import GeometryMetrics
from app.domain.engine.separate_costing import SeparateCostInputs


class IntegralPricingSnapshot(BaseModel):
    kind: Literal["integral"] = "integral"
    rates: MasterDataRates
    geometry: GeometryMetrics | None


class ModelPricingSnapshot(BaseModel):
    kind: Literal["model"] = "model"
    rates: MasterDataRates
    model: ModelCostingInputs


class SeparatePricingSnapshot(BaseModel):
    kind: Literal["separate"] = "separate"
    inputs: SeparateCostInputs
    funds: dict[str, CapacityFund]
    calendar_period: CalendarPeriodDTO
    calendar_entries: dict[str, list[CalendarEntryDTO]]


class PricingSnapshot(BaseModel):
    version: Literal[1] = 1
    machining_norms_version: Literal[1] = 1
    pricing: Annotated[
        IntegralPricingSnapshot | ModelPricingSnapshot | SeparatePricingSnapshot,
        Field(discriminator="kind"),
    ]
    price_blocked: bool
