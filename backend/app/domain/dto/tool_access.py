import math
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.dto.recognition import Vector

Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[str, Field(min_length=1, max_length=160)]
Component = Literal["setup", "cutter", "shank", "holder"]
Obstacle = Literal["finished_part", "workpiece", "fixture"]
CheckStatus = Literal["clear", "blocked", "incomplete"]


class ToolAssembly(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cutter_diameter_mm: Positive
    cutting_length_mm: Positive
    shank_diameter_mm: Positive
    stickout_mm: Positive
    holder_diameter_mm: Positive
    holder_length_mm: Positive

    @model_validator(mode="after")
    def check_stickout(self) -> "ToolAssembly":
        if self.cutting_length_mm > self.stickout_mm:
            raise ValueError("Режущая длина превышает вылет из оправки.")
        return self


class AxialMotion(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    tip_end_mm: Vector
    axis_toward_holder: Vector
    travel_mm: Positive
    clearance_mm: Positive
    phase: Literal["approach", "cutting"]

    @model_validator(mode="after")
    def check_axis(self) -> "AxialMotion":
        magnitude = math.hypot(*self.axis_toward_holder)
        if not math.isclose(magnitude, 1.0, abs_tol=1e-6):
            raise ValueError("Ось к оправке должна быть единичным вектором.")
        return self


class AccessMeshReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stl_id: UUID
    revision_sha256: Sha256


class StepToolAccessCase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Label
    setup_id: Label
    operation_id: Label
    operation_type: Label
    target_feature_ids: list[Label] = Field(min_length=1)
    source_reference: Label
    workpiece: AccessMeshReference
    fixtures: dict[Label, AccessMeshReference] = Field(max_length=32)
    allowed_removal: AccessMeshReference | None = None
    motion: AxialMotion
    tool: ToolAssembly


class StepToolAccessPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_sha256: Sha256
    mesh_sha256: Sha256
    occurrence_id: str | None = Field(
        default=None, pattern=r"^[1-9][0-9]*(\.[1-9][0-9]*)*$"
    )
    plate_dimensions_mm: tuple[Positive, Positive, Positive]
    cases: list[StepToolAccessCase] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def distinct_names(self) -> "StepToolAccessPlan":
        if len({case.name for case in self.cases}) != len(self.cases):
            raise ValueError("Имена сценариев должны быть уникальны.")
        return self


class CollisionFinding(BaseModel):
    component: Component
    obstacle: Obstacle
    intersection_mm3: Positive
    fixture_id: str | None = None


class ToolAccessCaseResult(BaseModel):
    name: str
    setup_id: str
    operation_id: str
    status: CheckStatus
    detail: str | None = None
    collisions: list[CollisionFinding] = Field(default_factory=list)


class ToolAccessReport(BaseModel):
    status: CheckStatus
    detail: str | None = None
    cases: list[ToolAccessCaseResult] = Field(default_factory=list)
