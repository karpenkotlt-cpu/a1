from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.dto.route import TurningCuttingModeDTO
from app.domain.dto.time_norms import TimeSourceDTO, TrajectoryTimingDTO
from app.domain.dto.tool_basket import ToolItemDTO, ToolItemUseDTO
from app.domain.dto.tool_registry import TOOL_REGISTRY_CODE

NonNegative = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=4)]
Share = Annotated[Decimal, Field(ge=0, le=1, max_digits=5, decimal_places=4)]
CalculationMode = Literal["integral", "separate"]

CostArticle = Literal[
    "material_purchase",
    "scrap_credit",
    "material_tzr",
    "labor",
    "additional_labor",
    "contributions",
    "depreciation",
    "energy",
    "tools",
    "special_tools",
    "cooperation",
    "shop_overhead",
    "plant_overhead",
    "commercial",
    "markup",
]
DIRECT_ARTICLES: tuple[CostArticle, ...] = (
    "material_purchase",
    "scrap_credit",
    "material_tzr",
    "labor",
    "additional_labor",
    "contributions",
    "depreciation",
    "energy",
    "tools",
    "special_tools",
    "cooperation",
)
OVERHEAD_ARTICLES: tuple[CostArticle, ...] = (
    "shop_overhead",
    "plant_overhead",
    "commercial",
)
ARTICLE_TITLES: dict[CostArticle, str] = {
    "material_purchase": "Закупка заготовки",
    "scrap_credit": "Возврат отходов",
    "material_tzr": "Транспортно-заготовительные расходы",
    "labor": "Основной ФОТ",
    "additional_labor": "Дополнительный ФОТ",
    "contributions": "Взносы",
    "depreciation": "Амортизация",
    "energy": "Электроэнергия",
    "tools": "Инструмент",
    "special_tools": "Специнструмент",
    "cooperation": "Кооперация",
    "shop_overhead": "РСЭО",
    "plant_overhead": "Общехозяйственные расходы",
    "commercial": "Коммерческие расходы",
    "markup": "Наценка",
}


class PercentRuleDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    percent: NonNegative
    base: list[CostArticle] = Field(min_length=1)


class CostPolicyDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=150)
    rounding: Literal["HALF_UP", "HALF_EVEN"]
    scrap_recovery: Share
    energy_tariff_per_kwh: NonNegative
    material_tzr: PercentRuleDTO
    additional_labor: PercentRuleDTO
    contributions: PercentRuleDTO
    shop_overhead: PercentRuleDTO
    plant_overhead: PercentRuleDTO
    commercial: PercentRuleDTO
    floor_articles: list[CostArticle] = Field(min_length=1)

    @model_validator(mode="after")
    def check_bases(self) -> "CostPolicyDTO":
        rules = (
            (self.material_tzr, ("material_purchase", "scrap_credit")),
            (self.additional_labor, ("labor",)),
            (self.contributions, ("labor", "additional_labor")),
            (self.shop_overhead, DIRECT_ARTICLES),
            (self.plant_overhead, (*DIRECT_ARTICLES, "shop_overhead")),
            (self.commercial, (*DIRECT_ARTICLES, "shop_overhead", "plant_overhead")),
        )
        for rule, allowed in rules:
            if len(rule.base) != len(set(rule.base)) or set(rule.base) - set(allowed):
                raise ValueError("База начисления должна состоять из доступных статей.")
        allowed_floor = set((*DIRECT_ARTICLES, *OVERHEAD_ARTICLES))
        if (
            len(self.floor_articles) != len(set(self.floor_articles))
            or set(self.floor_articles) - allowed_floor
        ):
            raise ValueError("Укажите статьи цены отсечения без повторов и наценки.")
        return self


class CostPolicyVersionDTO(CostPolicyDTO):
    version: int


class SplitCenterProfileDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operator_rate_per_hour: NonNegative | None = None
    depreciation_per_hour: NonNegative | None = None
    electric_power_kw: NonNegative | None = None
    electric_load_factor: Share | None = None


class StepTimeNormDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    minutes_per_part: NonNegative
    operator_fraction: Share
    tool_basket_code: str | None = Field(min_length=1, max_length=50)
    tool_items: list[ToolItemUseDTO] | None = Field(default=None, min_length=1)
    cutting_mode: TurningCuttingModeDTO | None = None
    time_source: TimeSourceDTO | None = None
    trajectory: TrajectoryTimingDTO | None = None

    @model_validator(mode="after")
    def check_tool_items(self) -> "StepTimeNormDTO":
        from_trajectory = self.time_source is not None and (
            self.time_source.kind == "trajectory"
        )
        if from_trajectory != (self.trajectory is not None):
            raise ValueError("Для времени по CAM укажите источник и траекторию.")
        if self.trajectory is not None and abs(
            self.trajectory.minutes_per_part() - self.minutes_per_part
        ) > Decimal("0.001"):
            raise ValueError(
                "Тшт расходится со временем по траектории более чем на 0,001 мин."
            )
        if self.tool_items is not None:
            if self.tool_basket_code is None:
                raise ValueError("Для поимённого списания укажите корзину.")
            if len({item.item_id for item in self.tool_items}) != len(self.tool_items):
                raise ValueError("Укажите количество позиции в одной строке перехода.")
        elif self.tool_basket_code == TOOL_REGISTRY_CODE:
            raise ValueError("Для списания по реестру выберите позиции инструмента.")
        return self


class SetupTimeNormDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minutes_per_batch: NonNegative
    operator_fraction: Share
    time_source: TimeSourceDTO | None = None


class ShaftCostNormsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    steps: dict[str, StepTimeNormDTO]
    setups: dict[int, SetupTimeNormDTO]


class ShaftCostNormsVersionDTO(ShaftCostNormsDTO):
    version: int


class CostAmountDTO(BaseModel):
    batch: Decimal | None
    unit: Decimal | None


class ToolCostFactorsDTO(BaseModel):
    material_wear: Decimal
    replacement: Decimal
    regrind_cost: Decimal
    regrind_resource: int


class ToolItemChargeDTO(ToolItemUseDTO):
    item: ToolItemDTO | None
    factors: ToolCostFactorsDTO | None


class CostLineDTO(BaseModel):
    code: CostArticle
    title: str
    step_id: str | None = None
    setup_number: int | None = None
    is_setup: bool = False
    source: str
    basis: Decimal | None = None
    basis_unit: str | None = None
    rate: Decimal | None = None
    rate_unit: str | None = None
    amount: CostAmountDTO
    missing_reason: str | None = None
    tool_item: ToolItemChargeDTO | None = None


class EnergyLineDTO(BaseModel):
    step_id: str | None = None
    setup_number: int | None = None
    is_setup: bool = False
    center_code: str | None
    power_type: Literal["electric"] = "electric"
    power_kw: Decimal | None
    hours: Decimal | None
    load_factor: Decimal | None
    tariff_per_kwh: Decimal | None
    kwh: Decimal | None
    amount: CostAmountDTO


class ChargedTimeDTO(BaseModel):
    step_id: str | None = None
    setup_number: int | None = None
    is_setup: bool = False
    title: str
    center_code: str | None
    minutes_per_part: Decimal | None = None
    minutes_per_batch: Decimal | None = None
    operator_fraction: Decimal | None
    time_source: TimeSourceDTO | None = None
    cutting_minutes_per_part: Decimal | None = None

    def operator_minutes_per_batch(self, batch_size: int) -> Decimal | None:
        minutes = self.minutes_per_batch if self.is_setup else self.minutes_per_part
        if minutes is None or self.operator_fraction is None:
            return None
        return minutes * (1 if self.is_setup else batch_size) * self.operator_fraction


class ShaftTimeIntervalDTO(BaseModel):
    step_id: str
    title: str
    center_code: str | None
    start_min: Decimal
    end_min: Decimal
    duration_min: Decimal


class ShaftTimePlanDTO(BaseModel):
    intervals: list[ShaftTimeIntervalDTO]
    time_per_unit_with_setup_min: Decimal
    work_minutes_batch: Decimal
    setup_minutes_batch: Decimal
    workday_minutes: float
    work_center_transitions: int
    pause_per_transition_minutes: float
    inter_operation_minutes: float
    cooperation_lead_days: float
    working_days: float


class CostLevelDTO(BaseModel):
    title: str
    amount: CostAmountDTO


class SeparateCostReportDTO(BaseModel):
    route_key: str
    policy: CostPolicyVersionDTO | None
    norms: ShaftCostNormsVersionDTO | None
    profiles: dict[str, SplitCenterProfileDTO]
    lines: list[CostLineDTO]
    tooling_total: CostAmountDTO | None = None
    energy: list[EnergyLineDTO]
    time: list[ChargedTimeDTO]
    time_plan: ShaftTimePlanDTO | None = None
    technology: CostAmountDTO
    shop: CostAmountDTO
    production: CostAmountDTO
    full: CostAmountDTO
    floor: CostAmountDTO
    price: CostAmountDTO
    structure: list[CostLevelDTO]
    missing: list[str]
