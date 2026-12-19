from decimal import Decimal
from typing import Literal

from pydantic import BaseModel


class AdemTdmTimeUnitDTO(BaseModel):
    label: str | None
    code: str | None
    status: Literal["minutes", "default_minutes", "unsupported"]


class AdemTdmNormsDTO(BaseModel):
    cutting_time: Decimal | None = None
    auxiliary_time: Decimal | None = None
    setup_time: Decimal | None = None
    piece_time: Decimal | None = None
    piece_calculation_time: Decimal | None = None


class AdemTdmCuttingDTO(BaseModel):
    diameter_or_width_mm: Decimal | None
    travel_mm: Decimal | None
    depth_mm: Decimal | None
    passes: Decimal | None
    feed: Decimal | None
    feed_unit: str | None
    spindle_speed: Decimal | None
    spindle_speed_unit: str | None
    cutting_speed: Decimal | None
    cutting_speed_unit: str | None


class AdemTdmStepDTO(BaseModel):
    position: int
    number: str | None
    object_id: str | None
    kind: str | None
    description: str | None
    norms: AdemTdmNormsDTO
    cutting: AdemTdmCuttingDTO | None
    cutting_estimate_min: Decimal | None


class AdemTdmOperationDTO(BaseModel):
    position: int
    number: str | None
    object_id: str | None
    kind: str | None
    name: str | None
    machine_model: str | None
    batch_size: Decimal | None
    simultaneous_parts: Decimal | None
    piece_factor: Decimal | None
    rationing_units: str | None
    norms: AdemTdmNormsDTO
    steps: list[AdemTdmStepDTO]
    saved_step_time_count: int
    step_times_complete: bool
    steps_cutting_sum_min: Decimal | None
    steps_minus_operation_min: Decimal | None


class AdemTdmProcessDTO(BaseModel):
    position: int
    variant: str | None
    object_id: str | None
    part_name: str | None
    part_designation: str | None
    blank_mass: Decimal | None
    material_consumption: Decimal | None
    material_utilization: Decimal | None
    material_unit: str | None
    material_unit_code: str | None
    time_unit: AdemTdmTimeUnitDTO
    norms: AdemTdmNormsDTO
    operations: list[AdemTdmOperationDTO]


class AdemTdmIssueDTO(BaseModel):
    location: str
    field: str
    value: str
    reason: str


class AdemTdmDocumentDTO(BaseModel):
    filename: str
    sha256: str
    processes: list[AdemTdmProcessDTO]
    issues: list[AdemTdmIssueDTO]
