"""Проверка расчётного маршрута по карте, привязанной к STEP."""

import math
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.domain.dto.recognition import (
    PartRecognitionResult,
    RecognitionBalance,
    RecognitionOperation,
    RecognitionSource,
    Vector,
)

SourceMismatch = Literal["revision_mismatch", "occurrence_mismatch"]
ComparisonStatus = Literal[
    "compared",
    "recognition_unavailable",
    "revision_mismatch",
    "occurrence_mismatch",
    "stock_mismatch",
]
Process = Literal["drilling", "hole_milling"]
DIMENSION_TOLERANCE_MM = 0.01
CAM_PROCESSES: dict[str, Process] = {
    "DRILLING": "drilling",
    "HOLE_MILLING": "hole_milling",
}


class SetupReferencePart(BaseModel):
    designation: str
    step_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    occurrence_id: str | None = None


class SetupReferenceSource(BaseModel):
    file_name: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SetupReferenceStock(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    length_width_height_mm: tuple[PositiveFloat, PositiveFloat, PositiveFloat]


class SetupReferenceOperation(BaseModel):
    id: str
    cam_name: str


class SetupReferenceSetup(BaseModel):
    operations: list[SetupReferenceOperation]


class SetupFaceLink(BaseModel):
    operation_id: str
    step_face_ids: tuple[PositiveInt, ...] = Field(min_length=1)

    @field_validator("step_face_ids")
    @classmethod
    def sorted_faces(cls, face_ids: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(sorted(set(face_ids)))


class SetupReferenceLink(SetupFaceLink):
    model_config = ConfigDict(allow_inf_nan=False)

    diameter_mm: PositiveFloat
    review_status: str
    evidence: str


class ManualSetupLink(SetupFaceLink):
    status: Literal["candidate", "confirmed"]
    evidence: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]


class SetupReference(BaseModel):
    schema_version: Literal[1]
    purpose: Literal["route_reference"]
    part: SetupReferencePart
    source: SetupReferenceSource | None = None
    stock: SetupReferenceStock
    setups: list[SetupReferenceSetup]
    geometry_links: list[SetupReferenceLink]
    manual_links: list[ManualSetupLink] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_operation_ids(self) -> "SetupReference":
        ids = [op.id for setup in self.setups for op in setup.operations]
        unique = set(ids)
        if len(unique) != len(ids):
            raise ValueError("В карте есть повторяющиеся номера переходов.")
        if any(
            link.operation_id not in unique
            for link in (*self.geometry_links, *self.manual_links)
        ):
            raise ValueError(
                "Привязка граней ссылается на отсутствующий переход карты."
            )
        manual_ids = {link.operation_id for link in self.manual_links}
        if len(manual_ids) != len(self.manual_links):
            raise ValueError("Для перехода карты задано несколько ручных привязок.")
        return self


class RouteCandidate(BaseModel):
    op_id: str
    process: str
    method_basis: str | None
    target_feature_ids: list[str]


class GeometryCheck(BaseModel):
    operation_id: str
    cam_name: str
    expected_process: Process | None
    step_face_ids: tuple[int, ...]
    diameter_mm: float | None
    geometry_link_status: str
    evidence: str
    route_candidates: list[RouteCandidate]
    status: Literal[
        "geometry_missing",
        "geometry_ambiguous",
        "geometry_only",
        "same_process",
        "process_differs",
    ]
    manual_status: Literal["candidate", "confirmed"] | None = None


class ComparisonCounts(BaseModel):
    sheet: int
    calculation: int


class SetupComparison(BaseModel):
    part: SetupReferencePart
    stock_xyz_mm: Vector
    setup_counts: ComparisonCounts
    operation_counts: ComparisonCounts
    volume_balance: RecognitionBalance | None
    geometry_checks: list[GeometryCheck]
    unlinked_sheet_operations: list[str]


class SetupReferenceReport(BaseModel):
    status: ComparisonStatus
    designation: str
    source: SetupReferenceSource | None
    expected_stock_mm: Vector
    actual_stock_mm: Vector | None
    comparison: SetupComparison | None = None


def source_mismatch(
    reference: SetupReference, source: RecognitionSource
) -> SourceMismatch | None:
    if source.format != "step" or source.revision_sha256 != reference.part.step_sha256:
        return "revision_mismatch"
    position = source.assembly_position
    if (position.occurrence_id if position else None) != reference.part.occurrence_id:
        return "occurrence_mismatch"
    return None


def validate_manual_faces(reference: SetupReference, source: RecognitionSource) -> None:
    if not reference.manual_links:
        return
    known_faces = {face for face, _, _ in source.face_triangle_ranges}
    for link in reference.manual_links:
        missing = set(link.step_face_ids) - known_faces
        if missing:
            ids = ", ".join(str(face) for face in sorted(missing))
            raise ValueError(
                f"В расчётной сетке нет граней {ids} для перехода {link.operation_id}."
            )


def _cam_process(name: str) -> Process | None:
    ordinal, separator, label = name.partition("_")
    cam_name = label if separator and ordinal.isdecimal() else name
    return next(
        (
            process
            for prefix, process in CAM_PROCESSES.items()
            if cam_name == prefix or cam_name.startswith(prefix + "_")
        ),
        None,
    )


def _geometry_check(
    link: SetupReferenceLink | ManualSetupLink,
    operation: SetupReferenceOperation,
    candidates: list[tuple[RecognitionOperation, set[int], tuple[float, ...]]],
) -> GeometryCheck:
    expected = _cam_process(operation.cam_name)
    faces = set(link.step_face_ids)
    diameter = link.diameter_mm if isinstance(link, SetupReferenceLink) else None
    matches = [
        op
        for op, route_faces, diameters in candidates
        if route_faces == faces
        and (
            diameter is None
            or any(
                abs(actual - diameter) <= DIMENSION_TOLERANCE_MM for actual in diameters
            )
        )
    ]
    if len(matches) != 1:
        status = "geometry_missing" if not matches else "geometry_ambiguous"
    elif expected is None:
        status = "geometry_only"
    else:
        status = "same_process" if matches[0].type == expected else "process_differs"
    return GeometryCheck(
        operation_id=link.operation_id,
        cam_name=operation.cam_name,
        expected_process=expected,
        step_face_ids=link.step_face_ids,
        diameter_mm=diameter,
        geometry_link_status=link.review_status
        if isinstance(link, SetupReferenceLink)
        else link.status,
        evidence=link.evidence,
        route_candidates=[
            RouteCandidate(
                op_id=op.op_id,
                process=op.type,
                method_basis=op.method_basis,
                target_feature_ids=op.target_feature_ids,
            )
            for op in matches
        ],
        status=status,
        manual_status=link.status if isinstance(link, ManualSetupLink) else None,
    )


def _compare(
    reference: SetupReference, recognition: PartRecognitionResult
) -> SetupComparison:
    if reference.manual_links:
        validate_manual_faces(reference, recognition.source)
    operations = {op.id: op for setup in reference.setups for op in setup.operations}
    features = {feature.feature_id: feature for feature in recognition.features}
    route_operations = [op for setup in recognition.setups for op in setup.operations]
    candidates: list[tuple[RecognitionOperation, set[int], tuple[float, ...]]] = []
    for op in route_operations:
        targets = [features[key] for key in op.target_feature_ids if key in features]
        faces = {face for target in targets for face in target.face_ids}
        diameters = tuple(
            float(diameter)
            for target in targets
            if isinstance(
                diameter := target.dimensions.get("diameter_mm"), (int, float)
            )
        )
        candidates.append((op, faces, diameters))
    links: list[SetupReferenceLink | ManualSetupLink] = [
        *reference.geometry_links,
        *reference.manual_links,
    ]
    return SetupComparison(
        part=reference.part,
        stock_xyz_mm=reference.stock.length_width_height_mm,
        setup_counts=ComparisonCounts(
            sheet=len(reference.setups), calculation=len(recognition.setups)
        ),
        operation_counts=ComparisonCounts(
            sheet=len(operations), calculation=len(route_operations)
        ),
        volume_balance=recognition.volume_balance,
        geometry_checks=[
            _geometry_check(link, operations[link.operation_id], candidates)
            for link in links
        ],
        unlinked_sheet_operations=sorted(
            operations.keys() - {link.operation_id for link in links}
        ),
    )


def evaluate_setup_reference(
    reference: SetupReference,
    recognition: PartRecognitionResult | None,
    stock_mm: Vector | None,
) -> SetupReferenceReport:
    expected = reference.stock.length_width_height_mm
    report = SetupReferenceReport(
        status="recognition_unavailable",
        designation=reference.part.designation,
        source=reference.source,
        expected_stock_mm=expected,
        actual_stock_mm=stock_mm,
    )
    if recognition is None:
        return report
    if mismatch := source_mismatch(reference, recognition.source):
        report.status = mismatch
    elif stock_mm is None or not all(
        math.isclose(actual, required, rel_tol=0.0, abs_tol=0.0001)
        for actual, required in zip(stock_mm, expected, strict=True)
    ):
        report.status = "stock_mismatch"
    else:
        report.status = "compared"
        report.comparison = _compare(reference, recognition)
    return report
