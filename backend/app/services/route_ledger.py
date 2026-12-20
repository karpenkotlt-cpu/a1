"""Связь технологического маршрута с рассчитанными временами и начислениями."""

from decimal import Decimal

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CalculationResultDTO,
    CsgFeatureDTO,
    OperationBreakdownDTO,
    RouteLedgerDTO,
    RouteLedgerRowDTO,
)
from app.domain.engine.costing import ModelCostingInputs
from app.domain.engine.separate_costing import sum_known
from app.services.mesh_route import SuggestedRouteDTO


def build_route_ledger(
    result: CalculationResultDTO,
    request: CalculateRequestDTO | None = None,
    model: ModelCostingInputs | None = None,
) -> RouteLedgerDTO:
    report = result.report
    rows: list[RouteLedgerRowDTO] = []
    unallocated = None
    op_links: dict[str, list[int]] = {}
    for index, operation in enumerate(result.operations):
        for step_id in operation.route_step_ids or []:
            op_links.setdefault(step_id, []).append(index)

    if report is not None and report.stepped_shaft is not None:
        shaft = report.stepped_shaft
        separate = report.separate_cost
        unallocated = shaft.remaining_removed_mm3
        for step in shaft.steps:
            timings = (
                [line for line in separate.time if line.step_id == step.step_id]
                if separate
                else []
            )
            indices = op_links.get(step.step_id, [])
            piece = next((line for line in timings if not line.is_setup), None)
            setup = next((line for line in timings if line.is_setup), None)
            rows.append(
                RouteLedgerRowDTO(
                    step_id=step.step_id,
                    operation_code=step.operation_code,
                    title=step.title,
                    setup_number=step.setup_number,
                    removed_mm3=step.removed_mm3,
                    finish_area_mm2=step.finish_area_mm2,
                    face_ranges=step.geometry.face_ranges or (),
                    resource=step.assigned_resource,
                    time_status=step.time_status,
                    norm_source=step.norm_code,
                    minutes_per_part=piece.minutes_per_part if piece else None,
                    setup_minutes_per_batch=next(
                        (line.minutes_per_batch for line in timings if line.is_setup),
                        None,
                    ),
                    time_source=piece.time_source if piece else None,
                    setup_time_source=setup.time_source if setup else None,
                    operator_minutes_per_batch=(
                        sum_known(
                            line.operator_minutes_per_batch(request.batch_size)
                            for line in timings
                        )
                        if timings and request
                        else None
                    ),
                    operation_indices=indices,
                    cost_line_indices=[
                        index
                        for index, line in enumerate(separate.lines)
                        if line.step_id == step.step_id
                    ]
                    if separate
                    else [],
                    review_reason=_review_reason(result, indices)
                    or step.resources.reason,
                )
            )
    elif report is not None and report.mesh_route is not None:
        mesh_route = SuggestedRouteDTO.model_validate(report.mesh_route)
        if mesh_route.chip_volume_balance is not None:
            unallocated = mesh_route.chip_volume_balance.residual_mm3
        for mesh_step in mesh_route.features:
            if mesh_step.feature_id is None:
                continue
            indices = op_links.get(mesh_step.feature_id, [])
            pending = _review_reason(result, indices)
            minutes = None
            source = None
            if mesh_step.operation_code == "thread_external" and len(indices) == 1:
                threading = result.operations[indices[0]]
                if threading.route_step_ids == [mesh_step.feature_id]:
                    minutes = threading.charged_minutes_per_part
                    source = next(
                        (
                            line.time_source
                            for line in threading.time_lines or ()
                            if line.phase == "cutting"
                        ),
                        None,
                    )
            rows.append(
                RouteLedgerRowDTO(
                    step_id=mesh_step.feature_id,
                    operation_code=mesh_step.operation_code,
                    title=mesh_step.title,
                    setup_number=mesh_step.setup_number,
                    removed_mm3=mesh_step.exact_volume_mm3,
                    finish_area_mm2=mesh_step.finish_area_mm2,
                    face_ranges=mesh_step.face_ranges,
                    resource=mesh_step.assigned_resource,
                    time_status=(
                        "estimated"
                        if minutes is not None
                        else "grouped"
                        if indices and pending is None
                        else "missing"
                    ),
                    norm_source=", ".join(
                        dict.fromkeys(result.operations[i].code for i in indices)
                    )
                    or None,
                    minutes_per_part=minutes,
                    time_source=source,
                    operation_indices=indices,
                    review_reason=pending
                    or (
                        mesh_step.resources.reason
                        if mesh_step.resources is not None
                        else None
                    ),
                )
            )
    elif model is not None and request is not None:
        rows.extend(_csg_rows(result, request, model))
        if model.stock.v_removed_base_mm3 > 0.0:
            for index, operation in enumerate(result.operations):
                if operation.phase == "main":
                    base = _group_row(index, operation)
                    base.title = "Базовое формообразование и общие затраты"
                    base.removed_mm3 = model.stock.v_removed_base_mm3
                    base.time_status = "grouped"
                    rows.append(base)
                    break

    represented = {index for row in rows for index in row.operation_indices}
    rows.extend(
        _group_row(index, operation)
        for index, operation in enumerate(result.operations)
        if index not in represented
    )
    return RouteLedgerDTO(rows=rows, unallocated_mm3=unallocated)


def _csg_rows(
    result: CalculationResultDTO,
    request: CalculateRequestDTO,
    model: ModelCostingInputs,
) -> list[RouteLedgerRowDTO]:
    by_phase: dict[str, int] = {
        op.phase: index for index, op in enumerate(result.operations) if op.phase
    }
    rows = []
    for feature in request.features:
        if not isinstance(feature, CsgFeatureDTO):
            continue
        cut = model.cuts.get(feature.feature_id)
        if cut is None:
            continue
        phase = (
            "inner"
            if feature.process_type == "BORE_H7" and "inner" in by_phase
            else "main"
        )
        index = by_phase.get(phase) if cut.v_cut_mm3 else None
        rows.append(
            RouteLedgerRowDTO(
                step_id=feature.feature_id,
                operation_code=feature.process_type,
                title=feature.name or feature.feature_id,
                removed_mm3=cut.v_cut_mm3,
                finish_area_mm2=cut.a_cut_mm2,
                time_status="grouped" if index is not None else "confirmed",
                norm_source=(
                    result.operations[index].code
                    if index is not None
                    else "Пустое пересечение"
                ),
                minutes_per_part=Decimal(0) if cut.v_cut_mm3 == 0 else None,
                operation_indices=[index] if index is not None else [],
                review_reason=_review_reason(result, [index])
                if index is not None
                else None,
            )
        )
    return rows


def _review_reason(result: CalculationResultDTO, indices: list[int]) -> str | None:
    return next(
        (
            result.operations[i].pending_reason
            for i in indices
            if result.operations[i].pending_reason
        ),
        None,
    )


def _group_row(index: int, operation: OperationBreakdownDTO) -> RouteLedgerRowDTO:
    volumes = [
        line.basis
        for line in operation.time_lines or []
        if line.basis_unit == "см³" and line.basis is not None
    ]
    areas = [
        line.basis
        for line in operation.time_lines or []
        if line.basis_unit == "дм²" and line.basis is not None
    ]
    return RouteLedgerRowDTO(
        step_id=f"group:{index}:{operation.code}",
        operation_code=operation.code,
        title=operation.name,
        removed_mm3=sum(volumes) * 1000 if volumes else None,
        finish_area_mm2=sum(areas) * 10000 if areas else None,
        time_status="missing" if operation.pending_reason else "estimated",
        norm_source=operation.code,
        minutes_per_part=(
            operation.charged_minutes_per_part
            if operation.charged_minutes_per_part is not None
            else Decimal(str(operation.machine_time_min))
        ),
        setup_minutes_per_batch=Decimal(str(operation.setup_time_min)),
        time_source=operation.time_lines[0].time_source
        if operation.time_lines
        else None,
        setup_time_source=operation.setup_time_source,
        operation_indices=[index],
        review_reason=operation.pending_reason,
    )
