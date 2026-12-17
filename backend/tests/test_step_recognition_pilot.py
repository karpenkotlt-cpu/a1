import hashlib
import json
import struct
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.domain.dto.recognition import (
    PartRecognitionResult,
    RecognitionBalance,
    RecognitionFeature,
    RecognitionOperation,
    RecognitionSetup,
    RecognitionSource,
    RecognitionStock,
)
from app.domain.engine.volume_guard import assess_volume_balance
from app.domain.setup_reference import SetupReference
from scripts import step_recognition_pilot
from scripts.step_recognition_pilot import (
    CaseComparison,
    FeatureLabel,
    FeatureScore,
    GeometryFormat,
    InvalidAnnotationAnchors,
    ModelLabels,
    PilotPart,
    PilotReference,
    ReferenceKind,
    _p95,
    check_pilot_inputs,
    compare_setup_sheet,
    evaluate_recognition_acceptance,
    main,
    prepare_annotation_drafts,
    score_features,
    validate_annotation_anchors,
)

REVISION = "1" * 64


def _recognition(
    format_: GeometryFormat, features: list[RecognitionFeature]
) -> PartRecognitionResult:
    return PartRecognitionResult(
        part_id=uuid4(),
        source=RecognitionSource(
            format=format_,
            revision_sha256=REVISION,
            mesh_sha256=REVISION,
            units_original="MM",
        ),
        features=features,
    )


@pytest.mark.parametrize(
    ("initial", "accounted", "residual", "status"),
    [
        (1000.0, 995.0, 5.0, "within_target"),
        (1000.0, 994.9, 5.1, "technologist_confirmation_required"),
        (1000.0, 980.0, 20.0, "technologist_confirmation_required"),
        (1000.0, 979.9, 20.1, "review_required"),
        (1231325.2, 1064863.6, 166461.7, "review_required"),
        (1000.0, 999.0, 0.0, "inconsistent"),
        (1000.0, 1000.1, -0.1, "inconsistent"),
        (0.0, 0.0, 0.0, "within_target"),
        (0.0, 0.0, 0.1, "review_required"),
        (1000.0, None, None, "unmeasured"),
    ],
)
def test_volume_acceptance_checks_residual_and_conservation(
    initial: float, accounted: float | None, residual: float | None, status: str
) -> None:
    assert assess_volume_balance(initial, accounted, residual).status == status


def test_volume_command_checks_saved_quote_even_if_saved_status_was_balanced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recognition = _recognition("step", [])
    recognition.volume_balance = RecognitionBalance(
        initial_removal_mm3=1000,
        accounted_removal_mm3=998,
        unaccounted_residual_mm3=0,
        status="balanced",
    )
    saved = tmp_path / "quote.json"
    saved.write_text(
        json.dumps(
            {"result": {"report": {"recognition": recognition.model_dump(mode="json")}}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys, "argv", ["step_recognition_pilot", str(saved), "--volume-balance"]
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "inconsistent"
    assert result["closure_error_mm3"] == 2
    assert result["balance"]["status"] == "balanced"


def test_step_accuracy_matches_each_label_once_and_ignores_route_duplicates() -> None:
    labels = ModelLabels(
        revision_sha256=REVISION,
        features=[
            FeatureLabel(label_id="left", kind="hole", anchor=4),
            FeatureLabel(
                label_id="right",
                kind="hole",
                anchor=8,
                dimensions_mm={"diameter_mm": 5.0, "depth_mm": 3.0},
            ),
        ],
    )
    recognition = _recognition(
        "step",
        [
            RecognitionFeature(
                feature_id="both",
                type="cylindrical_bore_wall",
                face_ids=[4, 8],
                source_confidence=1,
                dimensions={"diameter_mm": 5.02},
                data_origin=["brep_analytic"],
            ),
            RecognitionFeature(
                feature_id="left",
                type="cylindrical_bore_wall",
                face_ids=[4],
                source_confidence=1,
                data_origin=["brep_analytic"],
            ),
            RecognitionFeature(
                feature_id="extra",
                type="cylindrical_bore_wall",
                face_ids=[10],
                source_confidence=1,
                data_origin=["brep_analytic"],
            ),
            RecognitionFeature(
                feature_id="route_copy",
                type="hole_through",
                face_ids=[8],
                source_confidence=0.8,
                data_origin=["brep_mapped_mesh"],
            ),
        ],
    )
    result = score_features(labels, recognition, "step")
    assert result["precision"] == pytest.approx(2 / 3)
    assert result["recall"] == 1
    assert result["false_positives"] == ["extra"]
    assert result["false_negatives"] == []
    assert result["matches"][1]["feature_id"] == "both"
    dimensions = result["matches"][1]["dimension_errors_mm"]
    assert dimensions["diameter_mm"] == pytest.approx(0.02)
    assert dimensions["depth_mm"] is None


def test_stl_equal_counts_at_different_triangles_are_a_miss() -> None:
    labels = ModelLabels(
        revision_sha256=REVISION,
        features=[FeatureLabel(label_id="slot", kind="slot", anchor=12)],
    )
    recognition = _recognition(
        "stl",
        [
            RecognitionFeature(
                feature_id="incorrect",
                type="slot",
                face_ranges=((10, 12),),
                source_confidence=0.8,
                data_origin=["mesh_topology"],
            )
        ],
    )
    result = score_features(labels, recognition, "stl")
    assert result["matches"] == []
    assert result["false_negatives"] == ["slot"]
    assert result["false_positives"] == ["incorrect"]
    assert result["precision"] == result["recall"] == 0


def test_labels_are_bound_to_source_revision() -> None:
    with pytest.raises(ValueError, match="другой ревизии"):
        score_features(
            ModelLabels(revision_sha256="2" * 64, features=[]),
            _recognition("stl", []),
            "stl",
        )


@pytest.mark.parametrize(
    "stl",
    [
        b"solid header".ljust(80, b"\0")
        + struct.pack("<I12fH", 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0),
        b"""solid triangle
facet normal 0 0 1
  outer loop
    vertex 0 0 0
    vertex 1 0 0
    vertex 0 1 0
  endloop
endfacet
endsolid triangle
""",
    ],
)
def test_validate_annotation_anchors_uses_exact_face_ids_and_stl_bounds(
    stl: bytes,
) -> None:
    source = _recognition("step", []).source
    source.face_triangle_ranges = [(7, 0, 1)]
    reference = PilotReference(
        kind="synthetic",
        annotation_source="Test geometry",
        step=ModelLabels(
            revision_sha256=source.revision_sha256,
            features=[FeatureLabel(label_id="hole", kind="hole", anchor=7)],
        ),
        stl=ModelLabels(
            revision_sha256=hashlib.sha256(stl).hexdigest(),
            features=[FeatureLabel(label_id="hole", kind="hole", anchor=0)],
        ),
    )
    validate_annotation_anchors(reference, source, stl)

    reference.step.features[0].anchor = 1
    reference.stl.features[0].anchor = 1
    with pytest.raises(InvalidAnnotationAnchors) as exc:
        validate_annotation_anchors(reference, source, stl)
    assert exc.value.invalid_anchors == [
        {"format": "step", "label_id": "hole", "anchor": 1},
        {"format": "stl", "label_id": "hole", "anchor": 1},
    ]


def test_p95_uses_nearest_rank_for_small_samples() -> None:
    assert _p95([3.0, 1.0, 2.0]) == 3.0
    assert _p95([float(value) for value in range(20, 0, -1)]) == 19.0


def _pilot_case(
    root: Path,
    name: str,
    step: bytes,
    stl: bytes,
    *,
    occurrence_id: str | None = None,
    kind: ReferenceKind = "independent",
) -> PilotPart:
    step_path, stl_path = Path(f"{name}.step"), Path(f"{name}.stl")
    (root / step_path).write_bytes(step)
    (root / stl_path).write_bytes(stl)
    return PilotPart(
        name=name,
        family="plate",
        step=step_path,
        stl=stl_path,
        bbox_mm=(10, 20, 30),
        occurrence_id=occurrence_id,
        reference=PilotReference(
            kind=kind,
            annotation_source="Test drawing",
            step=ModelLabels(
                revision_sha256=hashlib.sha256(step).hexdigest(),
                features=[FeatureLabel(label_id="hole", kind="hole", anchor=1)],
            ),
            stl=ModelLabels(
                revision_sha256=hashlib.sha256(stl).hexdigest(),
                features=[FeatureLabel(label_id="hole", kind="hole", anchor=0)],
            ),
        ),
    )


def test_pilot_input_check_counts_distinct_labelled_pairs(tmp_path: Path) -> None:
    assembly = b"assembly"
    first = _pilot_case(tmp_path, "first", assembly, b"stl1", occurrence_id="1.1")
    second = _pilot_case(tmp_path, "second", assembly, b"stl2", occurrence_id="1.2")
    repeated = _pilot_case(tmp_path, "repeated", assembly, b"stl1", occurrence_id="1.1")
    repeated_stl = _pilot_case(tmp_path, "repeated-stl", b"step3", b"stl2")
    synthetic = _pilot_case(tmp_path, "synthetic", b"step4", b"stl4", kind="synthetic")
    unlabelled = _pilot_case(tmp_path, "unlabelled", b"step5", b"stl5")
    unlabelled.reference = None

    report = check_pilot_inputs(
        [first, second, repeated, repeated_stl, synthetic, unlabelled], tmp_path
    )
    assert report["status"] == "incomplete"
    assert report["eligible_independent_models"] == 2
    assert report["missing_independent_models"] == 13
    assert report["independent_models_by_family"] == {"plate": 2}
    assert report["independent_features_by_kind"] == {"hole": 2}
    rows = report["parts"]
    assert isinstance(rows, list)
    assert [row["status"] for row in rows] == [
        "eligible",
        "eligible",
        "invalid",
        "invalid",
        "excluded",
        "excluded",
    ]
    assert rows[2]["issues"] == [
        {"code": "duplicate_step_position", "duplicate_of": "first"},
        {"code": "duplicate_stl_revision", "duplicate_of": "first"},
    ]
    assert rows[3]["issues"] == [
        {"code": "duplicate_stl_revision", "duplicate_of": "second"}
    ]
    assert rows[4]["issues"] == [{"code": "synthetic_labels"}]
    assert rows[5]["issues"] == [{"code": "missing_labels"}]


def test_pilot_input_command_reports_missing_and_changed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parts = [
        _pilot_case(
            tmp_path, str(index), f"step{index}".encode(), f"stl{index}".encode()
        )
        for index in range(15)
    ]
    manifest = tmp_path / "pilot.json"
    manifest.write_text(json.dumps([part.model_dump(mode="json") for part in parts]))
    monkeypatch.setattr(
        sys, "argv", ["step_recognition_pilot", str(manifest), "--check-inputs"]
    )
    main()
    assert json.loads(capsys.readouterr().out)["status"] == "ready"

    (tmp_path / parts[0].step).write_bytes(b"changed")
    (tmp_path / parts[0].stl).unlink()
    (tmp_path / parts[1].stl).write_bytes(b"")
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "incomplete"
    assert report["invalid_parts"] == 2
    assert report["missing_independent_models"] == 2
    assert [issue["code"] for issue in report["parts"][0]["issues"]] == [
        "revision_mismatch",
        "unreadable_file",
    ]
    assert report["parts"][1]["issues"] == [{"code": "empty_file", "format": "stl"}]


def test_pilot_needs_features_to_measure_recognition(tmp_path: Path) -> None:
    parts = [
        _pilot_case(
            tmp_path, str(index), f"step{index}".encode(), f"stl{index}".encode()
        )
        for index in range(15)
    ]
    for part in parts:
        assert part.reference is not None
        part.reference.step.features.clear()
        part.reference.stl.features.clear()
    report = check_pilot_inputs(parts, tmp_path)
    assert report["eligible_independent_models"] == 15
    assert report["independent_features_by_kind"] == {}
    assert report["status"] == "incomplete"


def test_prepare_annotation_drafts_preserves_completed_and_partial_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    new = _pilot_case(tmp_path, "new", b"step1", b"stl1", occurrence_id="2.1")
    official = _pilot_case(tmp_path, "official", b"step2", b"stl2")
    new.reference = None
    manifest = tmp_path / "pilot.json"
    manifest.write_text(
        json.dumps([part.model_dump(mode="json") for part in (new, official)]),
        encoding="utf-8-sig",
    )
    monkeypatch.setattr(
        sys, "argv", ["step_recognition_pilot", str(manifest), "--prepare-annotations"]
    )
    main()
    draft_payload, official_payload = json.loads(capsys.readouterr().out)
    draft = PilotPart.model_validate(draft_payload)
    assert official_payload == official.model_dump(mode="json")
    assert draft.step == new.step
    assert draft.occurrence_id == new.occurrence_id
    assert draft.reference is not None
    assert draft.reference.kind == "draft"
    assert draft.reference.annotation_source == ""
    assert draft.reference.step.revision_sha256 == hashlib.sha256(b"step1").hexdigest()
    assert draft.reference.stl.revision_sha256 == hashlib.sha256(b"stl1").hexdigest()
    assert not draft.reference.step.features
    assert not draft.reference.stl.features
    assert new.reference is None

    draft.reference.step.features.append(
        FeatureLabel(label_id="hole", kind="hole", anchor=4)
    )
    partial = PilotPart.model_validate(draft.model_dump())
    assert prepare_annotation_drafts([partial], tmp_path) == [partial]
    check = check_pilot_inputs([partial, official], tmp_path)
    assert check["eligible_independent_models"] == 1
    rows = check["parts"]
    assert isinstance(rows, list)
    assert rows[0]["issues"] == [{"code": "draft_labels"}]
    assert rows[0]["status"] == "excluded"

    assert partial.reference is not None
    confirmed = {**partial.reference.model_dump(), "kind": "independent"}
    with pytest.raises(ValidationError, match="источник разметки"):
        PilotReference.model_validate(confirmed)
    confirmed["annotation_source"] = "Independent drawing"
    with pytest.raises(ValidationError, match="те же признаки"):
        PilotReference.model_validate(confirmed)


def test_preparing_annotation_drafts_detects_a_changed_file(tmp_path: Path) -> None:
    original = _pilot_case(tmp_path, "draft", b"step", b"stl", kind="draft")
    (tmp_path / original.stl).write_bytes(b"edited")
    with pytest.raises(ValueError, match="STL revision_mismatch"):
        prepare_annotation_drafts([original], tmp_path)


def _measured_case(
    name: str,
    *,
    kind: ReferenceKind = "independent",
    valid_stl: bool = True,
) -> CaseComparison:
    def score(dimension_error: float | None) -> FeatureScore:
        return {
            "matches": [
                {
                    "label_id": "hole",
                    "feature_id": "hole",
                    "dimension_errors_mm": {"diameter_mm": dimension_error},
                }
            ],
            "false_positives": [],
            "false_negatives": [],
            "precision": 1.0,
            "recall": 1.0,
        }

    return {
        "name": name,
        "family": "plate",
        "occurrence_id": None,
        "reference_kind": kind,
        "annotation_source": "Test drawing",
        "revision_sha256": {
            format_: hashlib.sha256(name.encode()).hexdigest()
            for format_ in ("step", "stl")
        },
        "bbox_reference_mm": (10, 20, 30),
        "step_max_bbox_error_mm": 0.51 - 0.5,
        "stl_max_bbox_error_mm": 0.15 if valid_stl else 0.9,
        "stl_valid_for_calculation": valid_stl,
        "paired_volume_error_percent": 0.0,
        "expected_counts": {"hole": 1},
        "step_counts": {"hole": 1},
        "stl_counts": {"hole": 1},
        "quiddity_counts": None,
        "step_worker_seconds": 0.1,
        "step_seconds": 0.2,
        "stl_seconds": 0.1,
        "quiddity_seconds": None,
        "feature_scores": {
            "step": score(0.01),
            "stl": score(0.15 if valid_stl else None),
        },
        "review_reasons": [],
    }


def test_invalid_anchors_are_reported_separately_and_other_cases_still_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = _pilot_case(tmp_path, "bad", b"step1", b"stl1", occurrence_id="1.1")
    good = _pilot_case(tmp_path, "good", b"step2", b"stl2")
    manifest = tmp_path / "pilot.json"
    manifest.write_text(
        json.dumps([part.model_dump(mode="json") for part in (bad, good)])
    )

    def measure(part: PilotPart, _root: Path) -> CaseComparison:
        if part.name == bad.name:
            raise InvalidAnnotationAnchors(
                [{"format": "stl", "label_id": "hole", "anchor": 99}]
            )
        return _measured_case(part.name)

    monkeypatch.setattr(step_recognition_pilot, "compare", measure)
    monkeypatch.setattr(step_recognition_pilot, "version", lambda _: "test-version")
    monkeypatch.setattr(sys, "argv", ["step_recognition_pilot", str(manifest)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert [part["name"] for part in report["parts"]] == ["good"]
    assert report["failed_parts"] == [
        {
            "name": "bad",
            "family": "plate",
            "occurrence_id": "1.1",
            "invalid_anchors": [{"format": "stl", "label_id": "hole", "anchor": 99}],
        }
    ]
    assert all(row["false_negatives"] == 0 for row in report["summary"])


def test_recognition_acceptance_uses_independent_labels_and_clean_stl() -> None:
    cases = [_measured_case(str(index)) for index in range(14)]
    cases.append(_measured_case("damaged stl", valid_stl=False))
    synthetic = _measured_case("synthetic", kind="synthetic")
    synthetic["step_max_bbox_error_mm"] = 1.0
    result = evaluate_recognition_acceptance([*cases, synthetic], run_complete=True)
    assert result["status"] == "passed"
    formats = result["formats"]
    assert isinstance(formats, dict)
    assert formats["step"]["samples"] == 15
    assert formats["stl"]["samples"] == 14
    assert formats["stl"]["excluded_invalid_meshes"] == 1
    assert formats["step"]["criteria"]["precision"]["threshold"] == 0.96
    assert formats["stl"]["criteria"]["recall"]["threshold"] == 0.88
    assert formats["step"]["criteria"]["bbox_error_mm"]["status"] == "passed"

    cases[0]["feature_scores"]["step"]["false_positives"].append("extra")
    cases[0]["feature_scores"]["stl"]["matches"][0]["dimension_errors_mm"] = {
        "diameter_mm": None
    }
    failed = evaluate_recognition_acceptance(cases, run_complete=True)
    assert failed["status"] == "failed"
    checks = failed["formats"]
    assert isinstance(checks, dict)
    assert checks["step"]["criteria"]["precision"]["status"] == "failed"
    assert checks["stl"]["metrics"]["feature_dimensions_missing"] == 1
    assert checks["stl"]["criteria"]["feature_dimension_error_mm"]["status"] == "failed"


def test_acceptance_marks_missing_measurements_or_incomplete_runs() -> None:
    cases = [_measured_case(str(index)) for index in range(15)]
    assert (
        evaluate_recognition_acceptance(cases, run_complete=False)["status"]
        == "incomplete"
    )
    assert (
        evaluate_recognition_acceptance(cases[:14], run_complete=True)["status"]
        == "incomplete"
    )
    for case in cases:
        case["feature_scores"]["step"]["matches"][0]["dimension_errors_mm"].clear()
    result = evaluate_recognition_acceptance(cases, run_complete=True)
    assert result["status"] == "incomplete"
    formats = result["formats"]
    assert isinstance(formats, dict)
    assert formats["step"]["criteria"]["feature_dimension_error_mm"]["value"] is None


def test_acceptance_command_checks_manifest_and_exits_on_failed_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parts = [
        _pilot_case(
            tmp_path, str(index), f"step{index}".encode(), f"stl{index}".encode()
        )
        for index in range(15)
    ]
    synthetic = _pilot_case(tmp_path, "smoke-test", b"step", b"stl", kind="synthetic")
    manifest = tmp_path / "pilot.json"

    def write_manifest(independent: list[PilotPart]) -> None:
        manifest.write_text(
            json.dumps(
                [part.model_dump(mode="json") for part in [*independent, synthetic]]
            )
        )

    run: list[str] = []
    over_tolerance = False
    unreadable_part: str | None = None

    def measure(part: PilotPart, _root: Path) -> CaseComparison:
        run.append(part.name)
        if part.name == unreadable_part:
            raise ValueError("Invalid STL in acceptance test")
        case = _measured_case(part.name)
        if over_tolerance:
            case["step_max_bbox_error_mm"] = 0.02
        return case

    monkeypatch.setattr(step_recognition_pilot, "compare", measure)
    monkeypatch.setattr(step_recognition_pilot, "version", lambda _: "test-version")
    monkeypatch.setattr(
        sys, "argv", ["step_recognition_pilot", str(manifest), "--acceptance"]
    )
    write_manifest(parts[:14])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    assert (
        json.loads(capsys.readouterr().out)["recognition_acceptance"]["status"]
        == "incomplete"
    )
    assert not run

    write_manifest(parts)
    main()
    assert (
        json.loads(capsys.readouterr().out)["recognition_acceptance"]["status"]
        == "passed"
    )
    assert run == [part.name for part in parts]

    over_tolerance = True
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert (
        report["recognition_acceptance"]["formats"]["step"]["criteria"][
            "bbox_error_mm"
        ]["status"]
        == "failed"
    )
    assert report["recognition_acceptance"]["status"] == "failed"

    over_tolerance = False
    unreadable_part = parts[0].name
    run.clear()
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["recognition_acceptance"]["status"] == "incomplete"
    assert report["recognition_acceptance"]["independent_samples"] == 14
    assert [part["name"] for part in report["failed_parts"]] == [unreadable_part]
    assert run == [part.name for part in parts]


def test_setup_sheet_agreement_requires_geometry_and_process() -> None:
    reference = SetupReference.model_validate(
        {
            "schema_version": 1,
            "purpose": "route_reference",
            "part": {"designation": "plate", "step_sha256": REVISION},
            "stock": {"length_width_height_mm": [110, 155, 80]},
            "setups": [
                {
                    "operations": [
                        {"id": "U1/01", "cam_name": "01_DRILLING_COPY"},
                        {"id": "U1/02", "cam_name": "02_HOLE_MILLING"},
                    ]
                }
            ],
            "geometry_links": [
                {
                    "operation_id": operation_id,
                    "step_face_ids": [20],
                    "diameter_mm": 43.5,
                    "review_status": "candidate",
                    "evidence": "Cylinder wall",
                }
                for operation_id in ("U1/01", "U1/02")
            ],
        }
    )
    recognition = _recognition(
        "step",
        [
            RecognitionFeature(
                feature_id="hole",
                type="hole_through",
                face_ids=[20],
                dimensions={"diameter_mm": 43.5},
                source_confidence=0.5,
                data_origin=["brep_mapped_mesh"],
            )
        ],
    )
    recognition.stock = RecognitionStock(
        type="plate",
        profile_dimensions_mm={"length": 110, "width": 155, "height": 80},
        stock_volume_mm3=1_364_000,
        total_removal_mm3=900_000,
    )
    recognition.setups = [
        RecognitionSetup(
            setup_id="1",
            operations=[
                RecognitionOperation(
                    op_id="OP-10",
                    sequence=10,
                    type="drilling",
                    target_feature_ids=["hole"],
                )
            ],
        )
    ]
    comparison = compare_setup_sheet(reference, recognition)
    checks = comparison["geometry_checks"]
    assert isinstance(checks, list)
    assert [check["status"] for check in checks] == ["same_process", "process_differs"]
    assert checks[1]["geometry_link_status"] == "candidate"
    operation = recognition.setups[0].operations[0]
    operation.type = "hole_milling"
    operation.method_basis = "Test decision for U1/02"
    reviewed = compare_setup_sheet(reference, recognition)["geometry_checks"]
    assert isinstance(reviewed, list)
    assert reviewed[1]["status"] == "same_process"
    assert reviewed[1]["geometry_link_status"] == "candidate"
    assert reviewed[1]["route_candidates"][0]["method_basis"] == operation.method_basis
    recognition.stock.profile_dimensions_mm["height"] = 81
    with pytest.raises(ValueError, match="plate dimensions"):
        compare_setup_sheet(reference, recognition)
    recognition.source.revision_sha256 = "2" * 64
    with pytest.raises(ValueError, match="STEP revision"):
        compare_setup_sheet(reference, recognition)
