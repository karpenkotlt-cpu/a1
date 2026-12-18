from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, JsonValue

from app.db.models.enums import CooperationServiceType, MachineType, PriceUnit
from app.domain.dto.adem90 import AdemSourceDTO
from app.domain.dto.capacity import DEFAULT_CAPACITY_HORIZON_DAYS
from app.domain.dto.route import ProcessCapability
from app.domain.dto.separate_cost import SplitCenterProfileDTO


class OperationRateReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    material_iso_group: str
    q_rough_cm3_min: Decimal
    s_finish_dm2_min: Decimal


class OperationReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    operation_type: str
    work_center_group: str
    min_tool_diameter_mm: Decimal | None
    setup_time_base_min: Decimal
    rates: list[OperationRateReadDTO] = Field(default_factory=list)


class OperationUpdateDTO(BaseModel):
    setup_time_base_min: Decimal | None = Field(
        default=None, ge=0, max_digits=6, decimal_places=1
    )


class OperationRateUpdateDTO(BaseModel):
    q_rough_cm3_min: Decimal | None = Field(
        default=None, gt=0, max_digits=8, decimal_places=3
    )
    s_finish_dm2_min: Decimal | None = Field(
        default=None, gt=0, max_digits=8, decimal_places=3
    )


class MeshOperationCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: Literal["SAW_CUT", "DRILL_CNC", "KEYWAY_CUT", "GEAR_HOBBING"]
    work_center_group: str = Field(min_length=1, max_length=50)
    setup_time_base_min: Decimal = Field(ge=0, max_digits=6, decimal_places=1)
    q_rough_cm3_min: Decimal = Field(gt=0, max_digits=8, decimal_places=3)
    s_finish_dm2_min: Decimal = Field(gt=0, max_digits=8, decimal_places=3)
    tool_set_cost: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    tool_life_min: Decimal = Field(gt=0, max_digits=8, decimal_places=2)


class MarketBenchmarkDTO(BaseModel):
    amount: int | None
    basis: str
    sources: dict[str, AnyHttpUrl] = Field(default_factory=dict)


class EquipmentMarketReferenceDTO(BaseModel):
    checked_on: date
    purchase: MarketBenchmarkDTO
    rate_per_hour: MarketBenchmarkDTO


class WorkCenterReadDTO(BaseModel):
    id: int
    code: str
    name: str
    machine_type: str
    group_code: str
    is_active: bool
    machine_rate_per_min: Decimal | None
    machine_cost: Decimal | None = None
    operator_rate_per_hour: Decimal | None
    market_reference: EquipmentMarketReferenceDTO | None = None
    equipment_type: str | None = None
    specifications: str | None = None
    data_reliability: str | None = None
    max_turning_diameter_mm: Decimal | None = None
    spindle_power_kw: Decimal | None = None
    max_rpm: int | None = None
    workspace_x_mm: Decimal | None = None
    workspace_y_mm: Decimal | None = None
    workspace_z_mm: Decimal | None = None
    route_capabilities: list[ProcessCapability] = Field(default_factory=list)
    split_cost_profile: SplitCenterProfileDTO | None = None
    # Происхождение из пакета ADEM90: привязанный паспорт, отличия, предложения.
    adem: AdemSourceDTO | None = None


class WorkCenterFieldsDTO(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    group_code: str | None = Field(default=None, min_length=1, max_length=50)
    equipment_type: str | None = Field(default=None, max_length=120)
    specifications: str | None = Field(default=None, max_length=4000)
    data_reliability: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    machine_rate_per_min: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=4
    )
    machine_cost: Decimal | None = Field(
        default=None, gt=0, max_digits=14, decimal_places=2
    )
    workspace_x_mm: Decimal | None = Field(
        default=None, gt=0, max_digits=8, decimal_places=1
    )
    workspace_y_mm: Decimal | None = Field(
        default=None, gt=0, max_digits=8, decimal_places=1
    )
    workspace_z_mm: Decimal | None = Field(
        default=None, gt=0, max_digits=8, decimal_places=1
    )
    max_turning_diameter_mm: Decimal | None = Field(
        default=None, gt=0, max_digits=8, decimal_places=1
    )
    max_rpm: int | None = Field(default=None, gt=0, le=2_147_483_647)
    spindle_power_kw: Decimal | None = Field(
        default=None, gt=0, max_digits=6, decimal_places=2
    )


class WorkCenterUpdateDTO(WorkCenterFieldsDTO):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    machine_type: MachineType | None = None
    split_cost_profile: SplitCenterProfileDTO | None = None
    route_capabilities: list[ProcessCapability] | None = Field(
        default=None, max_length=40
    )


class WorkCenterCreateDTO(WorkCenterFieldsDTO):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=50, pattern=r"^[A-Za-z0-9_\-]+$")
    name: str = Field(min_length=1, max_length=200)
    machine_type: MachineType


class CoefficientReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    coef_type: str
    code: str
    multiplier: Decimal
    description: str | None


class CoefficientUpdateDTO(BaseModel):
    multiplier: Decimal | None = Field(
        default=None, gt=0, max_digits=5, decimal_places=3
    )


class AuxiliaryOperationReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    fixed_time_min: Decimal
    rate_per_min: Decimal
    is_active: bool


class NsiAuditRowDTO(BaseModel):
    """Строка журнала изменений НСИ (audit trail, «честность» Этап 4)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_email: str
    entity: str
    entity_id: int | None
    revision: int | None = None
    changes: dict[str, JsonValue]
    created_at: datetime


class AuxiliaryOperationUpdateDTO(BaseModel):
    fixed_time_min: Decimal | None = Field(
        default=None, ge=0, max_digits=6, decimal_places=2
    )
    rate_per_min: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=4
    )
    is_active: bool | None = None


class DrillingRateReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    diameter_from_mm: Decimal
    diameter_to_mm: Decimal
    carbide_feed_mm_min: Decimal
    hss_feed_mm_min: Decimal


class DrillingRateUpdateDTO(BaseModel):
    carbide_feed_mm_min: Decimal | None = Field(
        default=None, gt=0, max_digits=6, decimal_places=1
    )
    hss_feed_mm_min: Decimal | None = Field(
        default=None, gt=0, max_digits=6, decimal_places=1
    )


class CapacityLoadReadDTO(BaseModel):
    id: int
    work_center_group: str
    horizon_days: int
    total_fund_minutes: Decimal
    scheduled_minutes: Decimal
    utilization_percent: float | None


class CapacityLoadCreateDTO(BaseModel):
    work_center_group: str = Field(min_length=1, max_length=50)
    horizon_days: int = Field(default=DEFAULT_CAPACITY_HORIZON_DAYS, ge=1, le=365)
    total_fund_minutes: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    scheduled_minutes: Decimal = Field(
        default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2
    )


class CapacityLoadUpdateDTO(BaseModel):
    horizon_days: int | None = Field(default=None, ge=1, le=365)
    total_fund_minutes: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    scheduled_minutes: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=2
    )


class CooperationServiceReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    service_type: CooperationServiceType
    unit: PriceUnit
    price_per_unit: Decimal
    contractor: str | None
    min_lot_qty: Decimal


class CooperationServiceCreateDTO(BaseModel):
    service_type: CooperationServiceType
    unit: PriceUnit
    price_per_unit: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    contractor: str | None = Field(default=None, max_length=100)
    min_lot_qty: Decimal = Field(
        default=Decimal("0.00"), ge=0, max_digits=10, decimal_places=2
    )


class CooperationServiceUpdateDTO(BaseModel):
    service_type: CooperationServiceType | None = None
    unit: PriceUnit | None = None
    price_per_unit: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    contractor: str | None = Field(default=None, max_length=100)
    min_lot_qty: Decimal | None = Field(
        default=None, ge=0, max_digits=10, decimal_places=2
    )
