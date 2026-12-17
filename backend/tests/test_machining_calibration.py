import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.domain.dto.calculation import (
    CalculationReportDTO,
    CalculationResultDTO,
    CalculationTimeLineDTO,
    OperationBreakdownDTO,
)
from app.domain.dto.separate_cost import (
    ChargedTimeDTO,
    SeparateCostReportDTO,
    StepTimeNormDTO,
)
from app.domain.dto.time_norms import TimeSourceDTO
from app.domain.engine.tolerance import tolerance_rule
from scripts.calibrate_machining import (
    CamTransition,
    PilotDataset,
    _compare_cam_transition,
    _statistics,
    evaluate,
)
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL
from tests.test_quotes import _auth, _login, _payload


def test_it_ranges_have_exact_priority_and_require_full_coverage() -> None:
    rules = {"IT8": 1.8, "IT8-9": 1.65, "IT7-10": 1.4, "IT12-14": 0.65}
    assert tolerance_rule("IT8", rules) == "IT8"
    assert tolerance_rule("IT9", rules) == "IT8-9"
    assert tolerance_rule("IT14", rules) == "IT12-14"
    assert tolerance_rule("IT8-10", rules) == "IT7-10"
    assert tolerance_rule("IT8-12", rules) is None


def test_cam_norm_counts_segments_passes_and_auxiliary_events() -> None:
    fields = {
        "operator_fraction": "0.5",
        "tool_basket_code": None,
        "time_source": {"kind": "trajectory", "reference": "Расчётный тест"},
        "trajectory": {
            "segments": [
                {"kind": "cutting", "length_mm": 20, "feed_mm_min": 100, "passes": 2},
                {"kind": "approach_exit", "length_mm": 10, "feed_mm_min": 100},
                {"kind": "rapid", "length_mm": 50, "feed_mm_min": 1000},
            ],
            "tool_change_minutes_per_part": "0.20",
            "inspection_minutes_per_part": "0.25",
        },
    }
    norm = StepTimeNormDTO.model_validate({**fields, "minutes_per_part": "1.00"})
    assert norm.trajectory is not None
    assert norm.trajectory.minutes_per_part() == Decimal("1.00")
    assert norm.trajectory.cutting_minutes_per_part() == Decimal("0.40")
    with pytest.raises(ValidationError, match="Тшт расходится"):
        StepTimeNormDTO.model_validate({**fields, "minutes_per_part": "0.40"})


def test_control_reports_underestimation_and_rejects_reuse(
    client: TestClient, tmp_path: Path
) -> None:
    headers = _auth(_login(client, MANAGER_EMAIL))
    material = client.post(
        "/api/v1/materials",
        headers=_auth(_login(client, ADMIN_EMAIL)),
        json={
            "grade": "Контрольная сталь",
            "iso_group": "P",
            "density_g_cm3": "7.85",
            "machinability_factor": "1",
            "cost_per_kg": "120",
            "scrap_price_per_kg": "15",
        },
    )
    assert material.status_code == 201, material.text
    material_id = material.json()["id"]
    payload = _payload()
    payload["request"] = {
        **payload["request"],
        "material_id": material_id,
        "material_override_reason": None,
    }
    saved = client.post("/api/v1/quotes", json=payload, headers=headers)
    assert saved.status_code == 201, saved.text
    quote = saved.json()
    (tmp_path / "quote.json").write_text(json.dumps(quote), encoding="utf-8")
    case = {
        "part_id": "TEST-BUSHING",
        "revision": "1",
        "family": "bushing",
        "extents_mm": [160, 160, 80],
        "batch_size": quote["batch_size"],
        "quote_file": "quote.json",
        "route_card": "Тестовая карта",
        "evidence": "Проверка формулы",
        "time_source": "measurement",
        "cam_transitions": [
            {
                "cam_operation_id": "U1/01",
                "route_step_id": "unlinked",
                "cutting_min_per_part": "1.5",
                "reference": "CAM test rev.1",
                "approval": "Тест",
            },
        ],
        "actual": {
            "production_cost_batch": str(
                Decimal(quote["result"]["production_cost_batch"]) * 2
            )
        },
    }
    data = {
        "underestimate_threshold_pct": 50,
        "scopes": [
            {
                "family": "bushing",
                "material_ids": [material_id],
                "maximum_extents_mm": [200, 200, 200],
                "operation_codes": [
                    row["code"] for row in quote["result"]["operations"]
                ],
                "technology_approval": "Тест",
                "costing_approval": "Тест",
            }
        ],
        "calibration": [],
        "control": [case, {**case, "part_id": "OUTSIDE", "extents_mm": [250, 160, 80]}],
    }
    result = evaluate(PilotDataset.model_validate(data), tmp_path)
    control = result["control"]["bushing"]
    assert control["cases"][1]["status"] == "outside_pilot_scope"
    assert control["cam_transition_status_counts"] == {
        "step_not_found": 1,
        "outside_pilot_scope": 1,
    }
    assert control["statistics"]["production_cost_batch"]["mean_signed_percent"] == -50
    assert control["statistics"]["production_cost_batch"]["underestimated"] == 1
    assert (
        control["statistics"]["production_cost_batch"][
            "significant_underestimate_share"
        ]
        == 1
    )
    with pytest.raises(ValidationError, match="обеих выборках"):
        PilotDataset.model_validate(
            {**data, "calibration": [{**case, "revision": "2"}]}
        )
    with pytest.raises(ValidationError, match="повторяется cam_operation_id"):
        PilotDataset.model_validate(
            {
                **data,
                "control": [{**case, "cam_transitions": case["cam_transitions"] * 2}],
            }
        )


def test_cam_comparison_uses_only_cutting_of_one_transition() -> None:
    expected = CamTransition(
        cam_operation_id="U1/02",
        route_step_id="toolpath",
        reference="CAM test rev.1",
        approval="Тест",
        cutting_min_per_part=Decimal("10"),
    )
    sources = TimeSourceDTO(kind="q_s_estimate", reference="Test Q/S")
    operation = OperationBreakdownDTO.model_construct(
        route_step_ids=["toolpath"],
        time_lines=[
            CalculationTimeLineDTO(
                title="Резание", phase="cutting", minutes=8.5, time_source=sources
            ),
            CalculationTimeLineDTO(title="Подвод", phase="auxiliary", minutes=3),
        ],
    )
    result = CalculationResultDTO.model_construct(operations=[operation], report=None)
    check = _compare_cam_transition(expected, result, in_scope=True)
    assert check.status == "passed"
    assert check.estimate_cutting_min_per_part == Decimal("8.5")
    assert check.signed_error_pct == -15
    assert check.estimate_sources == [sources]
    operation.time_lines[0].time_source = None
    assert _compare_cam_transition(expected, result, in_scope=True).status == (
        "missing_estimate_source"
    )
    operation.route_step_ids = ["toolpath", "other"]
    assert _compare_cam_transition(expected, result, in_scope=True).status == (
        "grouped_estimate"
    )


def test_cam_comparison_uses_frozen_separate_time_and_flags_same_reference() -> None:
    cam = TimeSourceDTO(kind="trajectory", reference="CAM test rev.1")
    expected = CamTransition(
        cam_operation_id="U1/03",
        route_step_id="finish",
        reference=cam.reference,
        approval="Тест",
        cutting_min_per_part=Decimal("10"),
    )
    row = ChargedTimeDTO(
        step_id="finish",
        title="Растачивание",
        center_code="CENTER",
        setup_number=1,
        minutes_per_part=Decimal("12"),
        operator_fraction=Decimal("0.5"),
        cutting_minutes_per_part=Decimal("11.51"),
        time_source=cam,
    )
    setup = row.model_copy(update={"is_setup": True})
    result = CalculationResultDTO.model_construct(
        report=CalculationReportDTO(
            schema_version=1,
            separate_cost=SeparateCostReportDTO.model_construct(time=[setup, row]),
        ),
    )
    check = _compare_cam_transition(expected, result, in_scope=True)
    assert check.status == "same_cam_reference"
    assert check.signed_error_pct is None
    expected.reference = "CAM test rev.2"
    check = _compare_cam_transition(expected, result, in_scope=True)
    assert check.status == "failed"
    assert check.signed_error_pct == Decimal("15.1")
    row.cutting_minutes_per_part = None
    assert _compare_cam_transition(expected, result, in_scope=True).status == (
        "missing_cutting_time"
    )


def test_absolute_error_percentiles_exclude_zero_actuals() -> None:
    pairs = [(Decimal(value), Decimal(100)) for value in (70, 90, 110, 150)]
    pairs.append((Decimal(25), Decimal(0)))
    result = _statistics(pairs, Decimal(30))
    assert result["relative_compared"] == 4
    assert result["actual_zero"] == 1
    assert result["median_absolute_percent"] == 20
    assert result["p90_absolute_percent"] == 50
    assert result["significant_underestimate_count"] == 1
    assert result["significant_underestimate_share"] == Decimal("0.25")
    assert _statistics(pairs, None)["significant_underestimate_share"] is None
    assert _statistics(pairs[-1:], Decimal(30))["median_absolute_percent"] is None
