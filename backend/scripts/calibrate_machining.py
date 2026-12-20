"""Compare saved quotes with production observations or read ADEM control files."""

import argparse
import json
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from math import ceil
from pathlib import Path
from statistics import median
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.adem90.cldata import calculate_cldata
from app.adem90.tdm_xml import parse_tdm_xml
from app.domain.dto.calculation import CalculationResultDTO
from app.domain.dto.quote import QuoteDetailDTO, QuoteRecalculationDTO
from app.domain.dto.time_norms import TimeSourceDTO
from app.domain.engine.separate_costing import sum_known
from scripts.turning_calibration import compare_second_setup

Family = Literal["shaft", "bushing", "plate", "housing", "gear", "rework"]
NonNegative = Annotated[Decimal, Field(ge=0)]
Positive = Annotated[Decimal, Field(gt=0)]
CAM_CUTTING_TOLERANCE_PCT = Decimal(15)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    piece_min_per_part: NonNegative | None = None
    cutting_min_per_part: NonNegative | None = None
    auxiliary_min_per_part: NonNegative | None = None
    setup_min_per_batch: NonNegative | None = None
    machine_min_per_batch: NonNegative | None = None
    operator_min_per_batch: NonNegative | None = None
    gross_kg_per_part: NonNegative | None = None
    chips_kg_per_part: NonNegative | None = None
    production_cost_batch: NonNegative | None = None
    tools_used: dict[str, NonNegative] = Field(default_factory=dict)


class PilotScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family: Family
    material_ids: set[int] = Field(min_length=1)
    maximum_extents_mm: tuple[Positive, Positive, Positive]
    operation_codes: set[str] = Field(min_length=1)
    technology_approval: str = Field(min_length=1)
    costing_approval: str = Field(min_length=1)


class CamTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    cam_operation_id: str = Field(min_length=1)
    route_step_id: str = Field(min_length=1)
    reference: str = Field(min_length=1)
    approval: str = Field(min_length=1)
    cutting_min_per_part: Positive


class PilotCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    family: Family
    extents_mm: tuple[Positive, Positive, Positive]
    batch_size: int = Field(ge=1)
    quote_file: Path
    route_card: str = Field(min_length=1)
    evidence: str = Field(min_length=1)
    time_source: Literal["cam", "measurement", "approved_norm"]
    actual: Observation
    cam_transitions: list[CamTransition] = Field(default_factory=list)

    @model_validator(mode="after")
    def distinct_cam_transitions(self) -> "PilotCase":
        for field in ("cam_operation_id", "route_step_id"):
            ids = {getattr(row, field) for row in self.cam_transitions}
            if len(ids) != len(self.cam_transitions):
                raise ValueError(f"В CAM-наборе повторяется {field}.")
        return self


class PilotDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scopes: list[PilotScope]
    calibration: list[PilotCase]
    control: list[PilotCase]
    underestimate_threshold_pct: Annotated[Decimal, Field(gt=0, le=100)] | None = None

    @model_validator(mode="after")
    def independent_control(self) -> "PilotDataset":
        overlap = {case.part_id for case in self.calibration} & {
            case.part_id for case in self.control
        }
        if overlap:
            raise ValueError(f"Детали в обеих выборках: {', '.join(sorted(overlap))}")
        return self


class CamTransitionComparison(CamTransition):
    status: Literal[
        "passed",
        "failed",
        "outside_pilot_scope",
        "step_not_found",
        "grouped_estimate",
        "missing_cutting_time",
        "invalid_cutting_time",
        "missing_estimate_source",
        "same_cam_reference",
    ]
    estimate_cutting_min_per_part: Decimal | None = None
    estimate_sources: list[TimeSourceDTO] = Field(default_factory=list)
    signed_error_pct: Decimal | None = None


class CaseComparison(BaseModel):
    part_id: str
    revision: str
    quote_id: int
    calculation_version: str | None
    route_card: str
    evidence: str
    time_source: Literal["cam", "measurement", "approved_norm"]
    status: Literal["in_scope", "outside_pilot_scope"]
    cam_cutting_within_15_percent: bool | None
    cam_transition_checks: list[CamTransitionComparison]
    actual: Observation
    estimate: Observation


def _compare_cam_transition(
    expected: CamTransition, result: CalculationResultDTO, *, in_scope: bool
) -> CamTransitionComparison:
    reference = expected.model_dump()
    if not in_scope:
        return CamTransitionComparison(**reference, status="outside_pilot_scope")

    step_id = expected.route_step_id
    separate = result.report.separate_cost if result.report else None
    if separate is not None:
        rows = [
            row
            for row in separate.time
            if row.step_id == step_id
            and not row.is_setup
            and row.setup_number is not None
        ]
        if not rows:
            return CamTransitionComparison(**reference, status="step_not_found")
        if len(rows) != 1:
            return CamTransitionComparison(**reference, status="grouped_estimate")
        row = rows[0]
        estimate = row.cutting_minutes_per_part
        sources = [row.time_source] if row.time_source is not None else []
        source_count = 1
    else:
        operations = [
            operation
            for operation in result.operations
            if operation.execution == "machine"
            and step_id in (operation.route_step_ids or [])
        ]
        if not operations:
            return CamTransitionComparison(**reference, status="step_not_found")
        if any(
            set(operation.route_step_ids or []) != {step_id} for operation in operations
        ):
            return CamTransitionComparison(**reference, status="grouped_estimate")
        lines = [
            line
            for operation in operations
            for line in operation.time_lines or []
            if line.phase == "cutting"
        ]
        terms = [Decimal(str(line.minutes)) for line in lines]
        if any(not term.is_finite() or term < 0 for term in terms):
            return CamTransitionComparison(**reference, status="invalid_cutting_time")
        estimate = sum(terms, Decimal(0)) if terms else None
        sources = [line.time_source for line in lines if line.time_source is not None]
        source_count = len(lines)

    comparison = {
        **reference,
        "estimate_cutting_min_per_part": estimate,
        "estimate_sources": sources,
    }
    if estimate is None:
        return CamTransitionComparison(**comparison, status="missing_cutting_time")
    if not estimate.is_finite() or estimate < 0:
        return CamTransitionComparison(**reference, status="invalid_cutting_time")
    if any(
        source.kind == "trajectory" and source.reference == expected.reference
        for source in sources
    ):
        return CamTransitionComparison(**comparison, status="same_cam_reference")
    if len(sources) != source_count:
        return CamTransitionComparison(**comparison, status="missing_estimate_source")
    error = (
        (estimate - expected.cutting_min_per_part) * 100 / expected.cutting_min_per_part
    )
    return CamTransitionComparison(
        **comparison,
        status="passed" if abs(error) <= CAM_CUTTING_TOLERANCE_PCT else "failed",
        signed_error_pct=error,
    )


def _estimate(quote: QuoteDetailDTO) -> Observation:
    result, batch = quote.result, quote.batch_size
    separate = result.report.separate_cost if result.report else None
    if separate is not None:
        pieces = [row for row in separate.time if not row.is_setup]
        piece = sum_known(row.minutes_per_part for row in pieces) if pieces else None
        machine = [row for row in pieces if row.setup_number is not None]
        machine_minutes = sum_known(row.minutes_per_part for row in machine)
        setup = sum_known(
            row.minutes_per_batch for row in separate.time if row.is_setup
        )
        cutting = sum_known(row.cutting_minutes_per_part for row in machine)
        manual_minutes = sum_known(
            row.minutes_per_part for row in pieces if row.setup_number is None
        )
        auxiliary = (
            machine_minutes - cutting + manual_minutes
            if machine_minutes is not None
            and cutting is not None
            and manual_minutes is not None
            else None
        )
        operator = sum_known(
            row.operator_minutes_per_batch(batch) for row in separate.time
        )
        tools: dict[str, Decimal] = {}
        for line in separate.lines:
            use = line.tool_item
            if use and use.item and use.factors and line.basis is not None:
                key = str(use.item_id)
                resource = use.item.resource * use.factors.regrind_resource
                tools[key] = tools.get(key, Decimal(0)) + line.basis / resource
    else:
        operations = result.operations
        lines = [
            line for operation in operations for line in operation.time_lines or []
        ]
        cutting_terms = [
            Decimal(str(line.minutes)) for line in lines if line.phase == "cutting"
        ]
        auxiliary_terms = [
            Decimal(str(line.minutes)) for line in lines if line.phase == "auxiliary"
        ]
        auxiliary_terms.extend(
            Decimal(str(operation.reinstallation_time_min))
            for operation in operations
            if operation.reinstallation_time_min is not None
        )
        cutting = sum(cutting_terms, Decimal(0)) if cutting_terms else None
        auxiliary = sum(auxiliary_terms, Decimal(0)) if auxiliary_terms else None
        piece = sum_known((cutting, auxiliary))
        setup = Decimal(str(result.setup_time_min))
        machine_minutes = (
            sum_known(
                operation.charged_minutes_per_part
                for operation in operations
                if operation.execution == "machine"
            )
            if operations
            else None
        )
        operator, tools = None, {}
    return Observation(
        piece_min_per_part=piece,
        cutting_min_per_part=cutting,
        auxiliary_min_per_part=auxiliary,
        setup_min_per_batch=setup,
        machine_min_per_batch=(
            machine_minutes * batch + setup
            if machine_minutes is not None and setup is not None
            else None
        ),
        operator_min_per_batch=operator,
        gross_kg_per_part=Decimal(str(result.m_gross_kg)),
        chips_kg_per_part=(
            Decimal(str(result.mass_balance.chips_kg)) if result.mass_balance else None
        ),
        production_cost_batch=(
            (
                separate.production.batch
                if separate is not None
                else result.production_cost_batch
            )
            if result.price_per_part is not None
            else None
        ),
        tools_used=tools,
    )


def _statistics(
    pairs: Iterable[tuple[Decimal, Decimal]],
    underestimate_threshold_pct: Decimal | None,
) -> dict[str, object]:
    values = list(pairs)
    relative = [
        (estimate - actual) / actual * 100 for estimate, actual in values if actual > 0
    ]
    absolute = sorted(abs(value) for value in relative)
    under = [estimate < actual for estimate, actual in values]
    significant = (
        sum(value <= -underestimate_threshold_pct for value in relative)
        if underestimate_threshold_pct is not None
        else None
    )
    return {
        "compared": len(values),
        "underestimated": sum(under),
        "actual_zero": len(values) - len(relative),
        "relative_compared": len(relative),
        "mean_signed_percent": sum(relative) / len(relative) if relative else None,
        "mean_absolute_percent": (sum(absolute) / len(absolute) if absolute else None),
        "median_absolute_percent": median(absolute) if absolute else None,
        "p90_absolute_percent": (
            absolute[ceil(0.9 * len(absolute)) - 1] if absolute else None
        ),
        "significant_underestimate_count": significant,
        "significant_underestimate_share": (
            Decimal(significant) / len(relative)
            if significant is not None and relative
            else None
        ),
        "worst_underestimate_percent": max(
            (-value for value in relative if value < 0), default=Decimal(0)
        )
        if relative
        else None,
    }


def _in_scope(case: PilotCase, quote: QuoteDetailDTO, scopes: list[PilotScope]) -> bool:
    if (quote.rates_snapshot or {}).get("material_source") != "nsi":
        return False
    codes = {operation.code for operation in quote.result.operations}
    sizes = sorted(case.extents_mm)
    return any(
        scope.family == case.family
        and quote.material_id in scope.material_ids
        and bool(codes)
        and codes <= scope.operation_codes
        and all(
            size <= maximum
            for size, maximum in zip(
                sizes, sorted(scope.maximum_extents_mm), strict=True
            )
        )
        for scope in scopes
    )


def evaluate(dataset: PilotDataset, base: Path) -> dict[str, object]:
    output: dict[str, object] = {
        "underestimate_threshold_pct": dataset.underestimate_threshold_pct,
        "cam_cutting_tolerance_pct": CAM_CUTTING_TOLERANCE_PCT,
        "scopes": [
            {
                **scope.model_dump(),
                "material_ids": sorted(scope.material_ids),
                "operation_codes": sorted(scope.operation_codes),
            }
            for scope in dataset.scopes
        ],
    }
    for split, cases in (
        ("calibration", dataset.calibration),
        ("control", dataset.control),
    ):
        per_family: dict[Family, list[CaseComparison]] = {}
        for case in cases:
            quote = QuoteDetailDTO.model_validate_json(
                (base / case.quote_file).read_bytes()
            )
            if quote.batch_size != case.batch_size:
                raise ValueError(
                    f"Разный размер партии для {case.part_id} · {case.revision}"
                )
            estimate = _estimate(quote)
            cutting = estimate.cutting_min_per_part
            actual_cutting = case.actual.cutting_min_per_part
            cam_within_target = None
            inside = _in_scope(case, quote, dataset.scopes)
            if (
                inside
                and case.time_source == "cam"
                and cutting is not None
                and actual_cutting
            ):
                cam_within_target = (
                    abs(cutting - actual_cutting) * 100 / actual_cutting
                    <= CAM_CUTTING_TOLERANCE_PCT
                )
            per_family.setdefault(case.family, []).append(
                CaseComparison(
                    part_id=case.part_id,
                    revision=case.revision,
                    quote_id=quote.id,
                    calculation_version=quote.result.calculation_version,
                    route_card=case.route_card,
                    evidence=case.evidence,
                    time_source=case.time_source,
                    status="in_scope" if inside else "outside_pilot_scope",
                    cam_cutting_within_15_percent=cam_within_target,
                    cam_transition_checks=[
                        _compare_cam_transition(item, quote.result, in_scope=inside)
                        for item in case.cam_transitions
                    ],
                    actual=case.actual,
                    estimate=estimate,
                )
            )
        output[split] = {
            family: {
                "cases": [row.model_dump() for row in rows],
                "cam_transition_status_counts": dict(
                    Counter(
                        check.status
                        for row in rows
                        for check in row.cam_transition_checks
                    )
                ),
                "statistics": {
                    field: _statistics(
                        (
                            (getattr(row.estimate, field), getattr(row.actual, field))
                            for row in rows
                            if row.status == "in_scope"
                            and getattr(row.estimate, field) is not None
                            and getattr(row.actual, field) is not None
                        ),
                        dataset.underestimate_threshold_pct,
                    )
                    for field in Observation.model_fields
                    if field != "tools_used"
                },
            }
            for family, rows in per_family.items()
        }
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("dataset", type=Path, nargs="?")
    mode.add_argument("--schema", action="store_true")
    mode.add_argument("--adem-xml", type=Path, help="Control XML from ADEM")
    parser.add_argument("--adem-cldata", type=Path, help="Main CLDATA program")
    parser.add_argument("--adem-subprograms", type=Path, help="CLDATA subprograms")
    parser.add_argument(
        "--turning-result", type=Path, help="Internal quote recalculation JSON"
    )
    parser.add_argument(
        "--turning-stl", type=Path, help="STL from the same recalculation"
    )
    args = parser.parse_args()
    if args.adem_subprograms is not None and args.adem_cldata is None:
        parser.error("--adem-subprograms requires --adem-cldata")
    if args.adem_cldata is not None and args.adem_xml is None:
        parser.error("--adem-cldata requires --adem-xml")
    if (args.turning_result is None) != (args.turning_stl is None):
        parser.error("--turning-result and --turning-stl must be used together")
    if args.turning_result is not None and args.adem_cldata is None:
        parser.error("Turning comparison requires --adem-cldata")

    try:
        if args.schema:
            payload = PilotDataset.model_json_schema()
        elif args.adem_xml is not None:
            xml: Path = args.adem_xml
            document = parse_tdm_xml(xml.read_bytes(), xml.name)
            payload = {"xml": document.model_dump(mode="json")}
            if args.adem_cldata is not None:
                program: Path = args.adem_cldata
                subprograms: Path | None = args.adem_subprograms
                cldata = calculate_cldata(
                    program.read_bytes(),
                    program.name,
                    companion=subprograms.read_bytes() if subprograms else None,
                    document=document,
                )
                payload["cldata"] = cldata.model_dump(mode="json")
                if args.turning_result is not None:
                    calculation = QuoteRecalculationDTO.model_validate_json(
                        args.turning_result.read_bytes()
                    )
                    payload["turning_comparison"] = compare_second_setup(
                        calculation, args.turning_stl.read_bytes(), cldata
                    )
        else:
            dataset = PilotDataset.model_validate_json(args.dataset.read_bytes())
            payload = evaluate(dataset, args.dataset.parent)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
