from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
)

Vector = tuple[float, float, float]
FaceRanges = tuple[tuple[int, int], ...]
TransformRow = tuple[float, float, float, float]


class StepAssemblyPosition(BaseModel):
    occurrence_id: str
    definition_id: str
    name: str
    assembly_path: str
    multiplicity: int = Field(ge=1)
    # Row-major affine transform from part coordinates to assembly coordinates.
    transform_mm: tuple[TransformRow, TransformRow, TransformRow]


class StepAssemblyChoice(StepAssemblyPosition):
    review_reason: str | None = None


class StepAssemblyCatalog(BaseModel):
    kind: Literal["assembly"] = "assembly"
    revision_sha256: str
    positions: list[StepAssemblyChoice]


class RecognitionSource(BaseModel):
    format: Literal["step", "stl", "scad"]
    revision_sha256: str
    mesh_sha256: str
    units_original: str
    scale_to_mm: float | None = None
    healing_applied: list[str] = Field(default_factory=list)
    mesh_deviation_mm: float | None = None
    mesh_angle_rad: float | None = None
    initial_triangle_count: int | None = None
    face_triangle_ranges: list[tuple[int, int, int]] = Field(default_factory=list)
    assembly_position: StepAssemblyPosition | None = None

    def faces_in_ranges(self, ranges: FaceRanges) -> tuple[int, ...]:
        return tuple(
            sorted(
                face_id
                for face_id, first, last in self.face_triangle_ranges
                if any(start < last and end > first for start, end in ranges)
            )
        )


class StepHoleChoice(BaseModel):
    face_ids: tuple[Annotated[int, Field(ge=1)], ...] = Field(min_length=1)
    operation: Literal["drilling", "hole_milling"]
    basis: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]

    @field_validator("face_ids")
    @classmethod
    def sort_distinct_faces(cls, face_ids: tuple[int, ...]) -> tuple[int, ...]:
        if len(set(face_ids)) != len(face_ids):
            raise ValueError("Номера граней в переходе должны быть уникальны.")
        return tuple(sorted(face_ids))


class StepHoleReview(BaseModel):
    mesh_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    choices: tuple[StepHoleChoice, ...] = Field(min_length=1)

    @field_validator("choices")
    @classmethod
    def sort_distinct_choices(
        cls, choices: tuple[StepHoleChoice, ...]
    ) -> tuple[StepHoleChoice, ...]:
        seen: set[int] = set()
        for choice in choices:
            if seen.intersection(choice.face_ids):
                raise ValueError("Одну грань можно назначить только одному переходу.")
            seen.update(choice.face_ids)
        return tuple(sorted(choices, key=lambda choice: choice.face_ids))


class RecognitionAxis(BaseModel):
    origin: Vector | None = None
    direction: Vector
    confidence: float = Field(ge=0, le=1)


class RecognitionGeometry(BaseModel):
    part_volume_mm3: float
    surface_area_mm2: float
    bbox_dimensions_mm: Vector
    obb_dimensions_mm: Vector | None = None
    machining_class: Literal["turning", "milling", "turn_mill", "unknown"]
    primary_axis: RecognitionAxis | None = None
    slenderness_ratio_ld: float | None = None


class RecognitionStock(BaseModel):
    type: Literal["round_bar", "plate"]
    standard: str | None = None
    profile_dimensions_mm: dict[str, float]
    allowances_mm: dict[str, float] = Field(default_factory=dict)
    chuck_grip_length_mm: float | None = None
    stock_volume_mm3: float
    total_removal_mm3: float


class RecognitionAccess(BaseModel):
    approach_vectors: list[Vector] = Field(default_factory=list)
    min_tool_reach_mm: float | None = None
    max_holder_diameter_mm: float | None = None
    is_accessible: bool | None = None


class RecognitionFeature(BaseModel):
    feature_id: str
    type: str
    subtype: str | None = None
    face_ids: list[int] = Field(default_factory=list)
    face_ranges: FaceRanges = ()
    dimensions: dict[str, float | str | list[float] | None] = Field(
        default_factory=dict
    )
    accessibility: RecognitionAccess = Field(default_factory=RecognitionAccess)
    source_confidence: float = Field(ge=0, le=1)
    data_origin: list[str]
    review_flags: list[str] = Field(default_factory=list)


class RecognitionOperation(BaseModel):
    op_id: str
    sequence: int
    type: str
    target_feature_ids: list[str]
    removed_volume_mm3: float | None = None
    method_basis: str | None = None


class RecognitionSetup(BaseModel):
    setup_id: str
    machine_type: str | None = None
    workholding: str | None = None
    datum_face_ids: list[int] = Field(default_factory=list)
    spindle_axis: Vector | None = None
    operations: list[RecognitionOperation]


class RecognitionBalance(BaseModel):
    initial_removal_mm3: float
    accounted_removal_mm3: float | None = None
    unaccounted_residual_mm3: float | None = None
    residual_ratio_pct: float | None = None
    status: Literal[
        "balanced", "review_required", "unmeasured", "technologist_confirmed"
    ]


class StepInspection(BaseModel):
    triangle_count: int
    initial_triangle_count: int | None = None
    route_triangle_limit: int | None = None
    unresolved_face_ids: list[int] = Field(default_factory=list)


class PartRecognitionResult(BaseModel):
    schema_version: Literal["2.0.0"] = "2.0.0"
    part_id: UUID
    source: RecognitionSource
    geometry_summary: RecognitionGeometry | None = None
    stock: RecognitionStock | None = None
    features: list[RecognitionFeature] = Field(default_factory=list)
    setups: list[RecognitionSetup] = Field(default_factory=list)
    volume_balance: RecognitionBalance | None = None
    step_inspection: StepInspection | None = None
    review_required: bool = False
    review_reasons: list[str] = Field(default_factory=list)
