from decimal import Decimal

from app.domain.dto.calculation import CalculateRequestDTO, CalculationReportDTO
from app.domain.dto.drawing import DrawingRequirementsDTO
from app.domain.dto.recommendation import RecommendationDTO
from app.domain.dto.stock import StockComparisonDTO
from app.domain.engine.process_planner import OP_TURNING_FINISH


def _roughness(value: float | Decimal) -> str:
    return format(value, "g").replace(".", ",")


def _stock_recommendation(comparison: StockComparisonDTO) -> RecommendationDTO | None:
    for row in comparison.variants:
        variant = row.stock.variant_id
        if (
            variant == comparison.recommended_variant_id
            and variant != comparison.selected_variant_id
        ):
            diameter = row.stock.purchase.diameter_mm
            return RecommendationDTO(
                code="compare_stock",
                section="material",
                variant_id=variant,
                action=f"Сравните выбранную заготовку с кругом Ø{diameter:g} мм.",
                reason=(
                    "Круг из НСИ подходит по паспортам оборудования и занимает "
                    "первое место по закупочной стоимости и КИМ."
                ),
            )
    selected = next(
        (
            row
            for row in comparison.variants
            if row.stock.variant_id == comparison.selected_variant_id
        ),
        None,
    )
    if selected and selected.applicability != "compatible":
        return RecommendationDTO(
            code="verify_stock",
            section="material",
            variant_id=selected.stock.variant_id,
            action="Проверьте применимость выбранной заготовки.",
            reason=" ".join(selected.notes)
            or "Применимость по паспортам станков требует проверки.",
        )
    return None


def build_recommendations(
    request: CalculateRequestDTO, report: CalculationReportDTO
) -> list[RecommendationDTO]:
    recommendations = []
    shaft = report.stepped_shaft
    separate = report.separate_cost
    if shaft:
        for step in shaft.steps:
            if step.assigned_resource is None:
                recommendations.append(
                    RecommendationDTO(
                        code="assign_resource",
                        section="route",
                        step_id=step.step_id,
                        action="Проверьте закрепление и назначьте совместимый ресурс.",
                        reason=step.resources.reason
                        or "У перехода отсутствует назначенный станок.",
                    )
                )
            if separate and step.time_status == "missing":
                recommendations.append(
                    RecommendationDTO(
                        code="confirm_piece_time",
                        section="route",
                        step_id=step.step_id,
                        action="Подтвердите Тшт перехода.",
                        reason="Для перехода отсутствует норма штучного времени.",
                    )
                )
        if request.surface_roughness_ra is not None:
            finishes = [
                step for step in shaft.steps if step.operation_code == OP_TURNING_FINISH
            ]
            roughness = _roughness(request.surface_roughness_ra)
            recommendations.append(
                RecommendationDTO(
                    code="verify_roughness",
                    section="route",
                    step_id=finishes[0].step_id if len(finishes) == 1 else None,
                    action="Сверьте требование Ra с чистовой обработкой и контролем.",
                    reason=f"Для ответственной поверхности задано Ra {roughness} мкм.",
                )
            )
    if separate:
        for event in separate.time:
            if event.is_setup and event.minutes_per_batch is None:
                recommendations.append(
                    RecommendationDTO(
                        code="confirm_setup_time",
                        section="route",
                        step_id=event.step_id,
                        action="Подтвердите Тпз установа.",
                        reason=(
                            f"{event.title}. Тпз учитывается один раз на установ "
                            "для всей партии."
                        ),
                    )
                )
    if report.stock_comparison and (
        stock := _stock_recommendation(report.stock_comparison)
    ):
        recommendations.append(stock)
    return recommendations


def drawing_roughness_recommendation(
    request: CalculateRequestDTO, requirements: DrawingRequirementsDTO
) -> RecommendationDTO | None:
    specified = (
        Decimal(str(request.surface_roughness_ra))
        if request.surface_roughness_ra is not None
        else None
    )
    for zone in requirements.zones:
        value = zone.roughness_ra
        if value is None or (specified is not None and specified <= value):
            continue
        calculation = (
            f"В расчёте указано Ra {_roughness(specified)} мкм."
            if specified is not None
            else "Требование Ra в расчёте отсутствует."
        )
        return RecommendationDTO(
            code="compare_drawing_roughness",
            section="drawing",
            action="Сопоставьте ответственные поверхности расчёта с зонами чертежа.",
            reason=(
                f"Для зоны «{zone.zone}» чертежа подтверждено "
                f"Ra {_roughness(value)} мкм. {calculation}"
            ),
        )
    return None
