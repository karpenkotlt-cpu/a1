from decimal import Decimal

from app.domain.dto.separate_cost import ToolCostFactorsDTO
from app.domain.dto.tool_basket import ToolItemDTO
from app.domain.dto.tool_registry import ToolRegistryItemDTO
from app.domain.machining_norms import MACHINING_NORMS_V1 as NORMS


def registry_item_for_ledger(entry: ToolRegistryItemDTO) -> ToolItemDTO:
    return ToolItemDTO(
        id=entry.item_id,
        name=entry.name,
        designation=entry.designation,
        price=entry.price,
        resource=entry.resource,
        resource_unit=entry.resource_unit,
    )


def registry_cost_factors(
    entry: ToolRegistryItemDTO, material_wear: Decimal
) -> ToolCostFactorsDTO:
    return ToolCostFactorsDTO(
        material_wear=material_wear if entry.cutting_tool else Decimal(1),
        replacement=(
            NORMS.tool_replacement_multiplier if entry.cutting_tool else Decimal(1)
        ),
        regrind_cost=1 + entry.regrind_price_fraction * entry.regrind_count,
        regrind_resource=1 + entry.regrind_count,
    )


def item_usage_rate(item: ToolItemDTO, factors: ToolCostFactorsDTO) -> Decimal:
    return (
        item.price * factors.regrind_cost * factors.material_wear * factors.replacement
        / (item.resource * factors.regrind_resource)
    )
