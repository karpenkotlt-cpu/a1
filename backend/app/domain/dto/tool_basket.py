from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

ToolResourceUnit = Literal["parts", "minutes", "holes", "inspections", "insert_changes"]
TOOL_RESOURCE_LABELS: dict[ToolResourceUnit, str] = {
    "parts": "дет.", "minutes": "мин", "holes": "отв.",
    "inspections": "пров.", "insert_changes": "смен",
}


class ToolItemDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: UUID
    name: str = Field(min_length=1, max_length=120)
    designation: str | None = Field(default=None, min_length=1, max_length=120)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    resource: Decimal = Field(gt=0, max_digits=10, decimal_places=4)
    resource_unit: ToolResourceUnit


class ToolItemUseDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: UUID
    quantity: int = Field(gt=0, le=10_000)


class ToolBasketReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    operation_group: str
    material_iso_group: str
    tool_set_cost: Decimal
    tool_life_min: Decimal
    regrindable: bool
    diameter_from_mm: Decimal | None
    diameter_to_mm: Decimal | None
    items: list[ToolItemDTO] | None = None


class ToolBasketUpdateDTO(BaseModel):
    tool_set_cost: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    tool_life_min: Decimal | None = Field(
        default=None, gt=0, max_digits=8, decimal_places=2
    )
    regrindable: bool | None = None
    items: list[ToolItemDTO] | None = None

    @model_validator(mode="after")
    def check_item_ids(self) -> "ToolBasketUpdateDTO":
        if self.items is not None:
            if len({item.id for item in self.items}) != len(self.items):
                raise ValueError("Позиции корзины должны иметь разные идентификаторы.")
            if any(
                item.resource_unit not in ("parts", "minutes") for item in self.items
            ):
                raise ValueError("Укажите ресурс корзины в деталях или минутах.")
        return self
