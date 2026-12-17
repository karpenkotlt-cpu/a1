from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.domain.dto.route import ToolMaterialGroup

TOOL_REGISTRY_CODE = "TOOL_REGISTRY"


class ToolRegistryBudgetDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    resource: Decimal = Field(gt=0, max_digits=10, decimal_places=4)
    stock_qty: int = Field(ge=0, le=1_000_000)
    regrind_count: int = Field(ge=0, le=30)
    regrind_price_fraction: Decimal = Field(ge=0, le=1, decimal_places=4)


class ToolRegistryDataDTO(ToolRegistryBudgetDTO):
    category: str
    application: str
    name: str = Field(min_length=1, max_length=120)
    designation: str = Field(min_length=1, max_length=120)
    material: str
    dimensions: str
    stock_unit: str
    price_range: str
    resource_range: str
    resource_unit: Literal["minutes", "holes", "inspections", "insert_changes"]
    regrind_notes: str
    compatibility: str
    cutting_tool: bool = True
    blocked_reason: str | None = None
    linked_insert_id: int | None = None
    drill_type: Literal["CARBIDE", "HSS"] | None = None
    drill_diameter_mm: float | None = Field(default=None, gt=0)
    max_drill_depth_mm: float | None = Field(default=None, gt=0)
    milling_diameter_mm: float | None = Field(default=None, gt=0)
    max_milling_depth_mm: float | None = Field(default=None, gt=0)
    iso_groups: list[ToolMaterialGroup] = Field(default_factory=list, max_length=6)


class ToolRegistryItemDTO(ToolRegistryDataDTO):
    id: int
    item_id: UUID
