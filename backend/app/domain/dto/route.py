"""Входные данные и паспорт ресурсов для технологического маршрута."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Positive = Annotated[float, Field(gt=0, le=100_000, allow_inf_nan=False)]
CuttingValue = Annotated[float, Field(gt=0, allow_inf_nan=False)]
ToolMaterialGroup = Literal["P", "M", "K", "N", "S", "H"]
Process = Literal[
    "sawing",
    "turning",
    "boring",
    "face_recess",
    "drilling",
    "keyway",
    "gear_cutting",
    "milling",
]


class GearDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    teeth: int = Field(ge=12, le=256)
    module_mm: float = Field(gt=0, le=100, allow_inf_nan=False)
    helix_deg: float = Field(gt=-75, lt=75, allow_inf_nan=False)
    pressure_angle_deg: float = Field(gt=0, lt=60, allow_inf_nan=False)


class RouteDeclarations(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gear: GearDeclaration | None = None
    bore_tolerance: str | None = Field(
        default=None, pattern=r"^[A-Za-z]{1,2}[1-9][0-9]?$"
    )
    keyway_tolerance: str | None = Field(
        default=None, pattern=r"^[A-Za-z]{1,2}[1-9][0-9]?$"
    )


class CuttingParameterRangeDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minimum: CuttingValue | None = None
    maximum: CuttingValue | None = None

    @model_validator(mode="after")
    def check_range(self) -> "CuttingParameterRangeDTO":
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError("Начало диапазона режима резания больше его конца.")
        return self


class TurningCuttingLimitsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cutting_speed_m_min: CuttingParameterRangeDTO | None = None
    feed_mm_per_rev: CuttingParameterRangeDTO | None = None
    depth_of_cut_mm: CuttingParameterRangeDTO | None = None


class TurningCuttingModeDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tool_name: str = Field(min_length=1, max_length=120)
    cutting_speed_m_min: CuttingValue
    spindle_rpm: int = Field(gt=0, le=2_147_483_647)
    feed_mm_per_rev: CuttingValue
    depth_of_cut_mm: CuttingValue
    working_diameter_mm: Positive | None = None
    source: str | None = Field(default=None, min_length=1, max_length=200)


class TurningCuttingCheckDTO(BaseModel):
    max_rpm: int | None = None
    tool_limits: TurningCuttingLimitsDTO | None = None
    calculated_speed_m_min: float | None = None
    calculated_feed_mm_min: float | None = None
    issues: list[str] = Field(default_factory=list)


class RouteTool(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    iso_groups: list[ToolMaterialGroup] = Field(default_factory=list, max_length=6)
    registry_item_ids: list[Annotated[int, Field(gt=0)]] = Field(
        default_factory=list, max_length=10
    )
    min_diameter_mm: Positive | None = None
    max_diameter_mm: Positive | None = None
    reach_mm: Positive | None = None
    holder_diameter_mm: Positive | None = None
    corner_radius_mm: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    min_first_cut_diameter_mm: Positive | None = None
    max_first_cut_diameter_mm: Positive | None = None
    slot_width_mm: Positive | None = None
    # Диапазон ширины паза для инструмента без номинала (проволока ЭЭЗ):
    # ширину задаёт программа, а не инструмент.
    min_slot_width_mm: Positive | None = None
    max_slot_width_mm: Positive | None = None
    gear_module_mm: Positive | None = None
    gear_pressure_angle_deg: float | None = Field(default=None, gt=0, lt=60)
    turning_limits: TurningCuttingLimitsDTO | None = None

    @model_validator(mode="after")
    def check_ranges(self) -> "RouteTool":
        if self.registry_item_ids and not self.iso_groups:
            raise ValueError("Для комплекта из реестра укажите группы материала ISO.")
        if len(set(self.registry_item_ids)) != len(self.registry_item_ids):
            raise ValueError("Позиции комплекта инструмента должны быть уникальными.")
        for lower, upper in (
            (self.min_diameter_mm, self.max_diameter_mm),
            (self.min_first_cut_diameter_mm, self.max_first_cut_diameter_mm),
            (self.min_slot_width_mm, self.max_slot_width_mm),
        ):
            if lower is not None and upper is not None and lower > upper:
                raise ValueError("Начало диапазона больше его конца")
        return self


class ProcessCapability(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    process: Process
    workholding: str = Field(min_length=1, max_length=160)
    max_part_diameter_mm: Positive
    max_part_length_mm: Positive
    min_helix_deg: float | None = Field(default=None, ge=-75, le=75)
    max_helix_deg: float | None = Field(default=None, ge=-75, le=75)
    tools: list[RouteTool] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_helix(self) -> "ProcessCapability":
        if (
            self.min_helix_deg is not None
            and self.max_helix_deg is not None
            and self.min_helix_deg > self.max_helix_deg
        ):
            raise ValueError("Начало диапазона угла наклона больше его конца")
        return self


class ResourceCandidate(BaseModel):
    center_code: str
    center_name: str
    workholding: str
    tools: list[str]
    selected_tool: str | None = None
    tool_registry_item_ids: list[int] = Field(default_factory=list)
    group_code: str | None = None
    machine_rate_per_min: Decimal | None = None
    max_rpm: int | None = Field(default=None, exclude=True)
    matched_tools: list[RouteTool] = Field(default_factory=list, exclude=True)


class ResourceAssessment(BaseModel):
    status: Literal["compatible", "needs_data", "incompatible", "setup_review"]
    candidates: list[ResourceCandidate] = Field(default_factory=list)
    reason: str | None = None


class ShaftStepEditDTO(BaseModel):
    step_id: str
    setup_number: int = Field(ge=0)


class ShaftResourceSelectionDTO(BaseModel):
    center_code: str
    workholding: str


class ShaftRouteEditDTO(BaseModel):
    steps: list[ShaftStepEditDTO] = Field(min_length=1)
    setup_resources: dict[int, ShaftResourceSelectionDTO] = Field(default_factory=dict)


class RoundStockStateDTO(BaseModel):
    diameter_mm: float
    length_mm: float
    volume_mm3: float
    mass_kg: float


class RoundStockDTO(BaseModel):
    variant_id: str
    rule_version: int
    purchase: RoundStockStateDTO
    after_sawing: RoundStockStateDTO
    saw_kerf_mm: float
    facing_allowance_mm: float


class RadialCutDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    x_mm: float
    y_mm: float
    z_min_mm: float
    z_max_mm: float
    r_inner_mm: float
    r_outer_mm: float


class PlanStepGeometryDTO(BaseModel):
    z_start_mm: float
    z_end_mm: float
    diameter_mm: float
    d_from_mm: float | None
    d_to_mm: float | None
    zone_segments: tuple[tuple[float, float], ...]
    cut_zones: list[RadialCutDTO]
    face_ranges: tuple[tuple[int, int], ...] | None = None


class PlanStepDTO(BaseModel):
    step_id: str
    step_order: int
    operation_code: str
    title: str
    depends_on: tuple[str, ...]
    setup_number: int
    execution: Literal["machine"] = "machine"
    geometry: PlanStepGeometryDTO
    removed_mm3: float | None = None
    finish_area_mm2: float | None = None
    time_status: Literal["grouped", "confirmed", "missing"]
    norm_code: str | None = None
    resources: ResourceAssessment
    assigned_resource: ResourceCandidate | None = None
    resource_source: Literal["automatic", "manual"] | None = None
    cutting_mode_check: TurningCuttingCheckDTO | None = None


class SteppedShaftReportDTO(BaseModel):
    stock: RoundStockDTO
    steps: list[PlanStepDTO]
    axis_rotation: Literal["x", "y"] | None
    stock_center_xy: tuple[float, float]
    stock_z_start_mm: float
    mesh_face_count: int
    total_removed_mm3: float
    allocated_removed_mm3: float | None
    remaining_removed_mm3: float | None
    diagnostics: list[str]
    mesh_sha256: str | None = None
    route_geometry_key: str | None = None
    cut_ref: str | None = None
