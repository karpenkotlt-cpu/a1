from decimal import Decimal

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CalculationResultDTO,
    CsgFeatureDTO,
    T5Template,
)
from app.domain.dto.quote import (
    QuoteDecisionDTO,
    QuoteDecisionInputDTO,
    QuoteStatus,
    VerdictCode,
)

VERDICT_TITLES = {
    "GO": "РЕКОМЕНДОВАНО В РАБОТУ",
    "ATTENTION": "ТРЕБУЕТ СОГЛАСОВАНИЯ ТЕХНОЛОГА / ЦЕНЫ",
    "NO_GO": "ВЫСОКИЙ РИСК УБЫТКА",
}


def _high_risk_reasons(
    request: CalculateRequestDTO, result: CalculationResultDTO
) -> list[str]:
    reasons: list[str] = []
    score = 0
    margin = request.margin_percent
    if margin < 15:
        score += 2
        reasons.append(f"низкая маржа {margin:g}%")
    elif margin < 25:
        score += 1
        reasons.append(f"маржа {margin:g}%")

    if any(feature.tolerance.startswith("IT6") for feature in request.features):
        score += 2
        reasons.append("допуск IT6")
    elif any(feature.tolerance.startswith("IT7") for feature in request.features):
        score += 1
        reasons.append("допуск IT7")

    if request.material.iso_group != "P":
        score += 1
        reasons.append(f"материал ISO {request.material.iso_group}")
    template = request.base_template
    if isinstance(template, T5Template) and template.dimensions.removal_ratio > 0.7:
        score += 1
        reasons.append("корпус: съём >70%")
    if (
        template is None
        and request.blank_strategy == "REWORK_ONLY"
        and not any(isinstance(feature, CsgFeatureDTO) for feature in request.features)
    ):
        score += 1
        reasons.append("доработка без вырезов")
    floor = result.floor_price_per_part
    if (
        floor is not None
        and result.price_per_part is not None
        and result.price_per_part < floor
    ):
        score += 3
        reasons.append("цена ниже пола издержек (демпинг)")
    return reasons if score >= 3 else []


def evaluate_quote(
    request: CalculateRequestDTO,
    result: CalculationResultDTO,
    inputs: QuoteDecisionInputDTO,
    status: QuoteStatus,
) -> QuoteDecisionDTO:
    separate = result.report.separate_cost if result.report is not None else None
    production = (
        separate.production.unit
        if separate is not None
        else (
            sum((operation.cost for operation in result.operations), Decimal("0"))
            + (result.material_cost or Decimal("0"))
            + (result.tool_cost or Decimal("0"))
            + result.cooperation_cost
            + request.special_tool_cost / request.batch_size
        )
    )

    def decision(code: VerdictCode, reasons: list[str]) -> QuoteDecisionDTO:
        return QuoteDecisionDTO(
            code=code,
            title=VERDICT_TITLES[code],
            reasons=reasons,
            production_cost_per_unit=production,
        )

    floor = result.floor_price_per_part
    target = inputs.target_price_per_unit
    price = target if target is not None else result.price_per_part
    if separate is not None and separate.missing:
        return decision(
            "ATTENTION",
            [
                "Для цены КП заполните обязательные нормы раздельного расчёта.",
                *separate.missing,
            ],
        )
    if floor is not None and price is not None and price < floor:
        return decision(
            "NO_GO",
            [f"Цена {price:.2f} ₽/шт ниже цены отсечения {floor:.2f} ₽/шт"],
        )
    if result.capacity_zone == "RED":
        return decision("NO_GO", [result.capacity_zone_title or "Дефицит мощности"])

    reasons = list(dict.fromkeys([*result.warnings, *result.missing_normatives]))
    if status == "draft":
        reasons.insert(0, "Черновик расчёта требует подтверждения.")
    if result.kim is not None and result.kim < 0.35:
        reasons.append(f"Низкий КИМ {result.kim:.0%} — повышенный расход металла")
    if result.capacity_zone == "YELLOW":
        reasons.append(result.capacity_zone_title or "Высокая загрузка")
    full = separate.full.unit if separate is not None else production
    if target is not None and full is not None and full > 0:
        actual_margin = (target - full) / full * 100
        if target < full:
            reasons.append(
                f"Цена заказчика ниже полной себестоимости ({full:.2f} ₽/шт)"
            )
        elif actual_margin < inputs.margin_pct:
            margin = format(inputs.margin_pct.normalize(), "f")
            reasons.append(f"Маржа {actual_margin:.1f}% ниже целевой {margin}%")
    if risk := _high_risk_reasons(request, result):
        reasons.append(f"Риск-профиль: {', '.join(risk)}")
    return decision("ATTENTION" if reasons else "GO", reasons)
