"""Validate recognition against labelled models or a setup sheet."""

import argparse
import hashlib
import json
import math
import os
import platform
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from typing import Literal, TypedDict
from uuid import uuid4

import networkx as nx  # type: ignore[import-untyped]
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    TypeAdapter,
    model_validator,
)

from app.domain.dto.recognition import (
    PartRecognitionResult,
    RecognitionFeature,
    RecognitionSource,
    Vector,
)
from app.domain.engine.process_planner import count_stl_triangles
from app.domain.engine.volume_guard import (
    CLOSURE_TOLERANCE_MM3,
    RESIDUAL_REVIEW_PCT,
    RESIDUAL_TARGET_PCT,
    VolumeAssessment,
    assess_volume_balance,
)
from app.domain.setup_reference import SetupReference, evaluate_setup_reference
from app.services.mesh_route import suggest_route
from app.services.model_pipeline import StlValidationError, measure_uploaded_stl
from app.services.part_recognition import recognize_part
from app.services.step_import import StepImportError, convert_step

GeometryFormat = Literal["step", "stl"]
FeatureKind = Literal["hole", "pocket", "slot", "external_cylindrical_step"]
ReferenceKind = Literal["independent", "synthetic", "draft"]
FORMATS: tuple[GeometryFormat, GeometryFormat] = ("step", "stl")
DIMENSION_LIMIT_MM: dict[GeometryFormat, float] = {"step": 0.01, "stl": 0.15}
RECOGNITION_MINIMUM: dict[GeometryFormat, float] = {"step": 0.96, "stl": 0.88}
MIN_INDEPENDENT_MODELS = 15
EMPTY_FILE_SHA256 = hashlib.sha256(b"").hexdigest()


class FeatureLabel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    label_id: str = Field(min_length=1)
    kind: FeatureKind
    anchor: NonNegativeInt
    dimensions_mm: dict[
        Literal["diameter_mm", "depth_mm", "length_mm", "width_mm"], float
    ] = Field(default_factory=dict)


class ModelLabels(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    features: list[FeatureLabel]

    @model_validator(mode="after")
    def distinct_features(self) -> "ModelLabels":
        ids = {feature.label_id for feature in self.features}
        anchors = {(feature.kind, feature.anchor) for feature in self.features}
        if len(ids) != len(self.features) or len(anchors) != len(self.features):
            raise ValueError("Повторяются идентификаторы или опорные грани признаков.")
        return self


class PilotReference(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: ReferenceKind
    annotation_source: str
    step: ModelLabels
    stl: ModelLabels

    @model_validator(mode="after")
    def matching_reference_ids(self) -> "PilotReference":
        if any(feature.anchor == 0 for feature in self.step.features):
            raise ValueError("Нумерация граней STEP начинается с 1.")
        if self.kind == "draft":
            return self
        if not self.annotation_source:
            raise ValueError("Укажите источник разметки.")
        step_ids = {f.label_id: f.kind for f in self.step.features}
        stl_ids = {f.label_id: f.kind for f in self.stl.features}
        if step_ids != stl_ids:
            raise ValueError("Разметка STEP и STL должна описывать те же признаки.")
        return self


class PilotPart(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    name: str
    family: str = Field(default="unspecified", min_length=1)
    step: Path
    stl: Path
    bbox_mm: Vector
    expected_counts: dict[str, int] = Field(default_factory=dict)
    occurrence_id: str | None = Field(
        default=None, max_length=128, pattern=r"^[1-9][0-9]*(\.[1-9][0-9]*)*$"
    )
    reference: PilotReference | None = None


class FeatureMatch(TypedDict):
    label_id: str
    feature_id: str
    dimension_errors_mm: dict[str, float | None]


class FeatureScore(TypedDict):
    matches: list[FeatureMatch]
    false_positives: list[str]
    false_negatives: list[str]
    precision: float | None
    recall: float | None


class InvalidAnchor(TypedDict):
    format: GeometryFormat
    label_id: str
    anchor: int


class InvalidAnnotationAnchors(ValueError):
    def __init__(self, invalid_anchors: list[InvalidAnchor]) -> None:
        super().__init__("Опоры разметки отсутствуют в геометрии модели.")
        self.invalid_anchors = invalid_anchors


class CaseComparison(TypedDict):
    name: str
    family: str
    occurrence_id: str | None
    reference_kind: ReferenceKind | None
    annotation_source: str | None
    revision_sha256: dict[GeometryFormat, str]
    bbox_reference_mm: Vector
    step_max_bbox_error_mm: float
    stl_max_bbox_error_mm: float
    stl_valid_for_calculation: bool
    paired_volume_error_percent: float
    expected_counts: dict[str, int]
    step_counts: dict[str, int]
    stl_counts: dict[str, int]
    quiddity_counts: dict[str, int] | None
    step_worker_seconds: float
    step_seconds: float
    stl_seconds: float
    quiddity_seconds: float | None
    feature_scores: dict[GeometryFormat, FeatureScore]
    review_reasons: list[str]


class GeometryMetrics(TypedDict):
    labelled_samples: int
    true_positives: int | None
    false_positives: int | None
    false_negatives: int | None
    precision: float | None
    recall: float | None
    max_bbox_error_mm: float | None
    max_feature_dimension_error_mm: float | None
    dimension_tolerance_mm: float
    feature_dimensions_checked: int
    feature_dimensions_over_tolerance: int
    feature_dimensions_missing: int


AcceptanceStatus = Literal["passed", "failed", "incomplete"]
ComparisonDirection = Literal["at_least", "at_most"]


class CriterionResult(TypedDict):
    value: float | None
    threshold: float
    direction: ComparisonDirection
    status: AcceptanceStatus


def _feature_kind(feature: RecognitionFeature) -> str:
    if feature.type in {
        "cylindrical_bore_wall",
        "hole_through",
        "hole_blind",
        "boring",
    }:
        return "hole"
    return feature.type


def _predicts(
    recognition: PartRecognitionResult,
    format_: GeometryFormat,
) -> list[RecognitionFeature]:
    supported = {"hole", "pocket", "slot", "external_cylindrical_step"}
    return [
        feature
        for feature in recognition.features
        if _feature_kind(feature) in supported
        and (format_ == "stl" or "brep_analytic" in feature.data_origin)
    ]


def _has_anchor(
    feature: RecognitionFeature, anchor: int, format_: GeometryFormat
) -> bool:
    if format_ == "step":
        return anchor in feature.face_ids
    return any(first <= anchor < last for first, last in feature.face_ranges)


def _ratio(matches: int, total: int) -> float | None:
    return matches / total if total else None


def score_features(
    labels: ModelLabels, recognition: PartRecognitionResult, format_: GeometryFormat
) -> FeatureScore:
    if labels.revision_sha256 != recognition.source.revision_sha256:
        raise ValueError(
            f"Разметка {format_.upper()} относится к другой ревизии файла."
        )
    predicted = _predicts(recognition, format_)
    references = range(len(labels.features))
    candidates = range(len(references), len(references) + len(predicted))
    graph = nx.Graph()
    graph.add_nodes_from(references, bipartite=0)
    graph.add_nodes_from(candidates, bipartite=1)
    for index, label in enumerate(labels.features):
        graph.add_edges_from(
            (index, candidate)
            for candidate, feature in zip(candidates, predicted, strict=True)
            if label.kind == _feature_kind(feature)
            and _has_anchor(feature, label.anchor, format_)
        )
    pairing: dict[int, int] = nx.bipartite.hopcroft_karp_matching(
        graph, top_nodes=references
    )
    matches: list[FeatureMatch] = []
    for index in references:
        if index not in pairing:
            continue
        label = labels.features[index]
        feature = predicted[pairing[index] - len(references)]
        errors: dict[str, float | None] = {}
        for key, expected in label.dimensions_mm.items():
            measured = feature.dimensions.get(key)
            error = (
                abs(measured - expected) if isinstance(measured, (int, float)) else None
            )
            errors[key] = error if error is not None and math.isfinite(error) else None
        matches.append(
            {
                "label_id": label.label_id,
                "feature_id": feature.feature_id,
                "dimension_errors_mm": errors,
            }
        )
    return {
        "matches": matches,
        "false_positives": [
            feature.feature_id
            for candidate, feature in zip(candidates, predicted, strict=True)
            if candidate not in pairing
        ],
        "false_negatives": [
            label.label_id
            for index, label in enumerate(labels.features)
            if index not in pairing
        ],
        "precision": _ratio(len(matches), len(predicted)),
        "recall": _ratio(len(matches), len(references)),
    }


def _counts(recognition: PartRecognitionResult) -> dict[str, int]:
    format_: GeometryFormat = "step" if recognition.source.format == "step" else "stl"
    measured: Counter[str] = Counter({"hole": 0})
    for feature in _predicts(recognition, format_):
        kind = _feature_kind(feature)
        count = feature.dimensions.get("count") if kind == "hole" else None
        measured[kind] += int(count) if isinstance(count, (int, float)) else 1
    return dict(measured)


def _quiddity_counts(step_input: bytes) -> dict[str, int]:
    import quiddity

    result = quiddity.recognise(step_input)
    return {
        "hole": len(result.get("holes", [])),
        "pocket": len(result.get("pockets", [])),
        "slot": sum(
            len(result.get(key, []))
            for key in ("slots", "rectangular_blind_slots", "rectangular_through_slots")
        ),
        "external_cylindrical_step": len(result.get("turned_steps", [])),
    }


def _check_pair_files(
    part: PilotPart, root: Path
) -> tuple[dict[GeometryFormat, str], list[dict[str, str]]]:
    revisions: dict[GeometryFormat, str] = {}
    issues: list[dict[str, str]] = []
    for format_ in FORMATS:
        path = root / getattr(part, format_)
        try:
            with path.open("rb") as source:
                revision = hashlib.file_digest(source, "sha256").hexdigest()
        except OSError as exc:
            issues.append(
                {"code": "unreadable_file", "format": format_, "detail": str(exc)}
            )
            continue
        revisions[format_] = revision
        if revision == EMPTY_FILE_SHA256:
            issues.append({"code": "empty_file", "format": format_})
        elif (
            part.reference
            and getattr(part.reference, format_).revision_sha256 != revision
        ):
            issues.append({"code": "revision_mismatch", "format": format_})
    return revisions, issues


def prepare_annotation_drafts(parts: list[PilotPart], root: Path) -> list[PilotPart]:
    prepared = []
    for part in parts:
        revisions, issues = _check_pair_files(part, root)
        if issues:
            problems = ", ".join(
                f"{issue['format'].upper()} {issue['code']}" for issue in issues
            )
            raise ValueError(f"Проверьте файлы пары «{part.name}» ({problems}).")
        if part.reference is None:
            reference = PilotReference(
                kind="draft",
                annotation_source="",
                step=ModelLabels(revision_sha256=revisions["step"], features=[]),
                stl=ModelLabels(revision_sha256=revisions["stl"], features=[]),
            )
            part = part.model_copy(update={"reference": reference})
        prepared.append(part)
    return prepared


def check_pilot_inputs(parts: list[PilotPart], root: Path) -> dict[str, object]:
    step_positions: dict[tuple[str, str | None], str] = {}
    stl_revisions: dict[str, str] = {}
    families: Counter[str] = Counter()
    features: Counter[FeatureKind] = Counter()
    rows = []
    invalid = 0
    for part in parts:
        reference = part.reference
        revisions, issues = _check_pair_files(part, root)

        if issues:
            status = "invalid"
        elif reference is None or reference.kind != "independent":
            status = "excluded"
            issues.append(
                {
                    "code": "missing_labels"
                    if reference is None
                    else f"{reference.kind}_labels"
                }
            )
        else:
            step_position = (revisions["step"], part.occurrence_id)
            stl_revision = revisions["stl"]
            if step_position in step_positions:
                issues.append(
                    {
                        "code": "duplicate_step_position",
                        "duplicate_of": step_positions[step_position],
                    }
                )
            if stl_revision in stl_revisions:
                issues.append(
                    {
                        "code": "duplicate_stl_revision",
                        "duplicate_of": stl_revisions[stl_revision],
                    }
                )
            if issues:
                status = "invalid"
            else:
                status = "eligible"
                step_positions[step_position] = part.name
                stl_revisions[stl_revision] = part.name
                families[part.family] += 1
                features.update(label.kind for label in reference.step.features)
        invalid += status == "invalid"
        rows.append(
            {
                "name": part.name,
                "family": part.family,
                "occurrence_id": part.occurrence_id,
                "reference_kind": reference.kind if reference else None,
                "revision_sha256": revisions,
                "status": status,
                "issues": issues,
            }
        )

    eligible = families.total()
    missing = max(MIN_INDEPENDENT_MODELS - eligible, 0)
    return {
        "status": "incomplete" if missing or invalid or not features else "ready",
        "required_independent_models": MIN_INDEPENDENT_MODELS,
        "eligible_independent_models": eligible,
        "missing_independent_models": missing,
        "invalid_parts": invalid,
        "independent_models_by_family": dict(sorted(families.items())),
        "independent_features_by_kind": dict(sorted(features.items())),
        "parts": rows,
    }


def validate_annotation_anchors(
    reference: PilotReference, step_source: RecognitionSource, stl: bytes
) -> None:
    step_faces = {
        face for face, start, end in step_source.face_triangle_ranges if start < end
    }
    invalid: list[InvalidAnchor] = [
        {"format": "step", "label_id": feature.label_id, "anchor": feature.anchor}
        for feature in reference.step.features
        if feature.anchor not in step_faces
    ]
    if reference.stl.features:
        triangle_count = count_stl_triangles(stl)
        invalid.extend(
            {"format": "stl", "label_id": feature.label_id, "anchor": feature.anchor}
            for feature in reference.stl.features
            if feature.anchor >= triangle_count
        )
    if invalid:
        raise InvalidAnnotationAnchors(invalid)


def compare(part: PilotPart, root: Path) -> CaseComparison:
    step_input = (root / part.step).read_bytes()
    stl = (root / part.stl).read_bytes()
    revisions: dict[GeometryFormat, str] = {
        "step": hashlib.sha256(step_input).hexdigest(),
        "stl": hashlib.sha256(stl).hexdigest(),
    }
    if part.reference:
        for format_ in FORMATS:
            if getattr(part.reference, format_).revision_sha256 != revisions[format_]:
                raise ValueError(f"{part.name}: файл {format_.upper()} изменился.")
    started = perf_counter()
    step_mesh_bytes, step = convert_step(step_input, occurrence_id=part.occurrence_id)
    step_worker_runtime = perf_counter() - started
    step_mesh = measure_uploaded_stl(step_mesh_bytes)
    topology = recognize_part(
        uuid4(),
        step_mesh_bytes,
        step_mesh,
        suggest_route(step_mesh_bytes, step_mesh),
        step=step,
    )
    step_runtime = perf_counter() - started
    started = perf_counter()
    triangle_mesh = measure_uploaded_stl(stl)
    triangles = recognize_part(
        uuid4(), stl, triangle_mesh, suggest_route(stl, triangle_mesh)
    )
    stl_runtime = perf_counter() - started
    scores: dict[GeometryFormat, FeatureScore] = {}
    if part.reference and part.reference.kind != "draft":
        validate_annotation_anchors(part.reference, step.source, stl)
        scores = {
            "step": score_features(part.reference.step, topology, "step"),
            "stl": score_features(part.reference.stl, triangles, "stl"),
        }
    quiddity_counts = None
    quiddity_runtime = None
    if part.occurrence_id is None:
        started = perf_counter()
        quiddity_counts = _quiddity_counts(step_input)
        quiddity_runtime = perf_counter() - started
    assert topology.geometry_summary is not None
    lengths = topology.geometry_summary.bbox_dimensions_mm
    exact_volume = topology.geometry_summary.part_volume_mm3
    return {
        "name": part.name,
        "family": part.family,
        "occurrence_id": part.occurrence_id,
        "reference_kind": part.reference.kind if part.reference else None,
        "annotation_source": part.reference.annotation_source
        if part.reference
        else None,
        "revision_sha256": revisions,
        "bbox_reference_mm": part.bbox_mm,
        "step_max_bbox_error_mm": max(
            abs(a - b) for a, b in zip(lengths, part.bbox_mm, strict=True)
        ),
        "stl_max_bbox_error_mm": max(
            abs(a - b)
            for a, b in zip(triangle_mesh.extents_mm, part.bbox_mm, strict=True)
        ),
        "stl_valid_for_calculation": triangle_mesh.valid_for_calculation,
        "paired_volume_error_percent": (
            abs(exact_volume - triangle_mesh.volume_mm3) / exact_volume * 100
        ),
        "expected_counts": part.expected_counts,
        "step_counts": _counts(topology),
        "stl_counts": _counts(triangles),
        "quiddity_counts": quiddity_counts,
        "step_worker_seconds": step_worker_runtime,
        "step_seconds": step_runtime,
        "stl_seconds": stl_runtime,
        "quiddity_seconds": quiddity_runtime,
        "feature_scores": scores,
        "review_reasons": topology.review_reasons,
    }


def _p95(samples: list[float]) -> float:
    return sorted(samples)[math.ceil(0.95 * len(samples)) - 1]


def _exceeds_dimension_limit(error: float, limit: float) -> bool:
    return error > limit and not math.isclose(error, limit, rel_tol=1e-12)


def _geometry_metrics(
    cases: list[CaseComparison], format_: GeometryFormat
) -> GeometryMetrics:
    scores = [
        case["feature_scores"][format_]
        for case in cases
        if format_ in case["feature_scores"]
    ]
    matches = sum(len(score["matches"]) for score in scores)
    fp = sum(len(score["false_positives"]) for score in scores)
    fn = sum(len(score["false_negatives"]) for score in scores)
    errors = [
        error
        for score in scores
        for match in score["matches"]
        for error in match["dimension_errors_mm"].values()
    ]
    measured = [error for error in errors if error is not None]
    limit = DIMENSION_LIMIT_MM[format_]
    bbox_errors = [
        case["step_max_bbox_error_mm"]
        if format_ == "step"
        else case["stl_max_bbox_error_mm"]
        for case in cases
    ]
    return {
        "labelled_samples": len(scores),
        "true_positives": matches if scores else None,
        "false_positives": fp if scores else None,
        "false_negatives": fn if scores else None,
        "precision": _ratio(matches, matches + fp),
        "recall": _ratio(matches, matches + fn),
        "max_bbox_error_mm": max(bbox_errors, default=None),
        "max_feature_dimension_error_mm": max(measured, default=None),
        "dimension_tolerance_mm": limit,
        "feature_dimensions_checked": len(measured),
        "feature_dimensions_over_tolerance": sum(
            _exceeds_dimension_limit(error, limit) for error in measured
        ),
        "feature_dimensions_missing": len(errors) - len(measured),
    }


def summarize(results: list[CaseComparison]) -> list[dict[str, object]]:
    groups: dict[
        tuple[GeometryFormat, ReferenceKind | Literal["unlabelled"], str | None],
        list[CaseComparison],
    ] = defaultdict(list)
    for row in results:
        kind = row["reference_kind"] or "unlabelled"
        for format_ in FORMATS:
            groups[(format_, kind, row["family"])].append(row)
            groups[(format_, kind, None)].append(row)

    summary: list[dict[str, object]] = []
    for (format_, kind, family), cases in groups.items():
        times = [
            c["step_seconds"] if format_ == "step" else c["stl_seconds"] for c in cases
        ]
        summary.append(
            {
                "format": format_,
                "reference_kind": kind,
                "family": family,
                "models": len({case["revision_sha256"]["step"] for case in cases}),
                "samples": len(cases),
                "invalid_stl_samples": (
                    sum(not case["stl_valid_for_calculation"] for case in cases)
                    if format_ == "stl"
                    else None
                ),
                **_geometry_metrics(cases, format_),
                "recognition_p95_seconds": round(_p95(times), 3),
                "step_worker_p95_seconds": (
                    round(_p95([c["step_worker_seconds"] for c in cases]), 3)
                    if format_ == "step"
                    else None
                ),
            }
        )
    return summary


def _criterion(
    value: float | None, threshold: float, direction: ComparisonDirection
) -> CriterionResult:
    status: AcceptanceStatus = "incomplete"
    if value is not None:
        passed = (
            value >= threshold
            if direction == "at_least"
            else not _exceeds_dimension_limit(value, threshold)
        )
        status = "passed" if passed else "failed"
    return {
        "value": value,
        "threshold": threshold,
        "direction": direction,
        "status": status,
    }


def evaluate_recognition_acceptance(
    results: list[CaseComparison], *, run_complete: bool
) -> dict[str, object]:
    independent = [case for case in results if case["reference_kind"] == "independent"]
    by_format = {}
    statuses: set[AcceptanceStatus] = set()
    for format_ in FORMATS:
        cases = [
            case
            for case in independent
            if format_ == "step" or case["stl_valid_for_calculation"]
        ]
        metrics = _geometry_metrics(cases, format_)
        minimum = RECOGNITION_MINIMUM[format_]
        tolerance = DIMENSION_LIMIT_MM[format_]
        checks = {
            "precision": _criterion(metrics["precision"], minimum, "at_least"),
            "recall": _criterion(metrics["recall"], minimum, "at_least"),
            "bbox_error_mm": _criterion(
                metrics["max_bbox_error_mm"], tolerance, "at_most"
            ),
            "feature_dimension_error_mm": _criterion(
                metrics["max_feature_dimension_error_mm"], tolerance, "at_most"
            ),
        }
        if metrics["feature_dimensions_missing"]:
            checks["feature_dimension_error_mm"]["status"] = "failed"
        statuses.update(check["status"] for check in checks.values())
        by_format[format_] = {
            "samples": len(cases),
            "excluded_invalid_meshes": len(independent) - len(cases),
            "metrics": metrics,
            "criteria": checks,
        }

    if not run_complete or len(independent) < MIN_INDEPENDENT_MODELS:
        status = "incomplete"
    elif "failed" in statuses:
        status = "failed"
    else:
        status = "incomplete" if "incomplete" in statuses else "passed"
    return {
        "scope": "recognition_and_dimensions",
        "status": status,
        "independent_samples": len(independent),
        "required_independent_models": MIN_INDEPENDENT_MODELS,
        "formats": by_format,
    }


def compare_setup_sheet(
    reference: SetupReference, recognition: PartRecognitionResult
) -> dict[str, object]:
    stock_mm = None
    stock = recognition.stock
    if stock is not None and stock.type == "plate":
        sizes = stock.profile_dimensions_mm
        stock_mm = (
            sizes.get("length", 0),
            sizes.get("width", 0),
            sizes.get("height", 0),
        )
    report = evaluate_setup_reference(reference, recognition, stock_mm)
    if report.comparison is None:
        errors = {
            "revision_mismatch": "Use the STEP revision from the setup sheet.",
            "occurrence_mismatch": "Use the assembly position from the setup sheet.",
            "stock_mismatch": "Use the plate dimensions from the setup sheet.",
        }
        raise ValueError(errors[report.status])
    return report.comparison.model_dump(mode="json")


def check_volume_balance(recognition: PartRecognitionResult) -> dict[str, object]:
    balance = recognition.volume_balance
    assessment = VolumeAssessment("unmeasured")
    if balance is not None and balance.status != "unmeasured":
        assessment = assess_volume_balance(
            balance.initial_removal_mm3,
            balance.accounted_removal_mm3,
            balance.unaccounted_residual_mm3,
        )
    position = recognition.source.assembly_position
    return {
        "status": assessment.status,
        "format": recognition.source.format,
        "revision_sha256": recognition.source.revision_sha256,
        "occurrence_id": position.occurrence_id if position else None,
        "stock": recognition.stock.model_dump(mode="json")
        if recognition.stock
        else None,
        "balance": balance.model_dump(mode="json") if balance else None,
        "residual_ratio_pct": assessment.residual_ratio_pct,
        "closure_error_mm3": assessment.closure_error_mm3,
        "target_residual_pct": RESIDUAL_TARGET_PCT,
        "review_residual_pct": RESIDUAL_REVIEW_PCT,
        "closure_tolerance_mm3": CLOSURE_TOLERANCE_MM3,
        "recognition_review_required": recognition.review_required,
        "recognition_review_reasons": recognition.review_reasons,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input", type=Path, nargs="?", help="Pilot manifest or calculation JSON"
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--schema", action="store_true", help="Print the manifest JSON schema"
    )
    modes.add_argument(
        "--check-inputs",
        action="store_true",
        help="Check files and independent labels for the STEP pilot",
    )
    modes.add_argument(
        "--prepare-annotations",
        action="store_true",
        help="Create revision-bound drafts for manual STEP/STL annotation",
    )
    modes.add_argument(
        "--acceptance",
        action="store_true",
        help="Evaluate recognition and dimensions on the independent pilot sample",
    )
    modes.add_argument(
        "--setup-reference", type=Path, help="Compare a calculation with a setup sheet"
    )
    modes.add_argument(
        "--volume-balance",
        action="store_true",
        help="Check conservation and residual thresholds in a calculation JSON",
    )
    args = parser.parse_args()
    if args.setup_reference is not None or args.volume_balance:
        if args.input is None:
            parser.error("Provide a calculation or saved quote JSON.")
        try:
            payload = json.loads(args.input.read_bytes())
            result = payload.get("result", payload)
            recognition = PartRecognitionResult.model_validate(
                result["report"]["recognition"]
            )
            if args.volume_balance:
                comparison = check_volume_balance(recognition)
            else:
                reference = SetupReference.model_validate_json(
                    args.setup_reference.read_bytes()
                )
                comparison = compare_setup_sheet(reference, recognition)
            encoded = json.dumps(
                comparison, ensure_ascii=False, indent=2, allow_nan=False
            )
        except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
            parser.exit(2, f"{exc}\n")
        print(encoded)
        if args.volume_balance and comparison["status"] != "within_target":
            raise SystemExit(1)
        return
    adapter = TypeAdapter(list[PilotPart])
    if args.schema:
        print(json.dumps(adapter.json_schema(), ensure_ascii=False, indent=2))
        return
    if args.input is None:
        parser.error("provide a manifest or --schema")
    try:
        data = adapter.validate_json(args.input.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    if args.prepare_annotations:
        try:
            drafts = prepare_annotation_drafts(data, args.input.parent)
        except ValueError as exc:
            parser.exit(2, f"{exc}\n")
        print(adapter.dump_json(drafts, indent=2).decode("utf-8"))
        return
    input_check = None
    if args.check_inputs or args.acceptance:
        input_check = check_pilot_inputs(data, args.input.parent)
        if args.check_inputs:
            print(json.dumps(input_check, ensure_ascii=False, indent=2))
            if input_check["status"] != "ready":
                raise SystemExit(1)
            return
        if input_check["status"] != "ready":
            print(
                json.dumps(
                    {
                        "input_check": input_check,
                        "recognition_acceptance": evaluate_recognition_acceptance(
                            [], run_complete=False
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            raise SystemExit(1)
        data = [
            case
            for case in data
            if case.reference is not None and case.reference.kind == "independent"
        ]
    results: list[CaseComparison] = []
    failures: list[dict[str, object]] = []
    for case in data:
        try:
            results.append(compare(case, args.input.parent))
        except StepImportError as exc:
            failures.append(
                {"name": case.name, "family": case.family, "step_error": exc.code}
            )
        except InvalidAnnotationAnchors as exc:
            failures.append(
                {
                    "name": case.name,
                    "family": case.family,
                    "occurrence_id": case.occurrence_id,
                    "invalid_anchors": exc.invalid_anchors,
                }
            )
        except (OSError, StlValidationError, ValueError, IndexError) as exc:
            if not args.acceptance:
                raise
            failures.append(
                {"name": case.name, "family": case.family, "error": str(exc)}
            )
    output: dict[str, object] = {
        "quiddity_version": version("quiddity"),
        "environment": {
            "system": platform.system(),
            "logical_cpu_count": os.cpu_count(),
            "python": platform.python_version(),
        },
        "parts": results,
        "failed_parts": failures,
        "summary": summarize(results),
    }
    acceptance = None
    if args.acceptance:
        acceptance = evaluate_recognition_acceptance(results, run_complete=not failures)
        output.update(input_check=input_check, recognition_acceptance=acceptance)
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    if failures or (acceptance and acceptance["status"] != "passed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
