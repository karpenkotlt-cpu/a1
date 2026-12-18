from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

LengthMM = Annotated[Decimal, Field(gt=0, max_digits=9, decimal_places=3)]
ReserveMM = Annotated[Decimal, Field(ge=0, max_digits=9, decimal_places=3)]
PriceRub = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
PurchaseMode = Literal["bar", "bar_with_cutting", "cut_piece"]
OffcutUse = Literal["reuse", "scrap", "unvalued", "supplier"]


class StockLengthOfferDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    length_mm: LengthMM
    price: PriceRub | None = None
    supplier_url: HttpUrl | None = None


class StockCuttingServiceDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    price_per_cut: PriceRub | None = None
    returns_offcuts: bool = False
    supplier_url: HttpUrl | None = None


class StockProcurementTermsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    saw_kerf_mm: LengthMM = Decimal("4")
    clamp_allowance_mm: ReserveMM = Decimal(0)
    reusable_from_mm: LengthMM | None = None
    bars: list[StockLengthOfferDTO] = Field(default_factory=list, max_length=30)
    cut_pieces: list[StockLengthOfferDTO] = Field(default_factory=list, max_length=30)
    cutting_service: StockCuttingServiceDTO | None = None

    @model_validator(mode="after")
    def validate_offers(self) -> "StockProcurementTermsDTO":
        for offers in (self.bars, self.cut_pieces):
            if len({offer.length_mm for offer in offers}) != len(offers):
                raise ValueError("Длины предложений одного вида должны различаться.")
        if self.cutting_service is not None and not self.bars:
            raise ValueError("Услуга резки требует предложения на хлыст.")
        return self


class StockPurchaseSelectionDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: PurchaseMode
    length_mm: LengthMM


class BarCutPatternDTO(BaseModel):
    bar_count: int
    pieces_per_bar: int
    offcut_per_bar_mm: Decimal
    offcut_use: OffcutUse | None
    free_offcut_per_bar_mm: Decimal | None = None


class StockProcurementVariantDTO(BaseModel):
    selection: StockPurchaseSelectionDTO
    quantity: int
    max_pieces_per_bar: int | None = None
    cuts: int
    patterns: list[BarCutPatternDTO]
    purchased_kg: Decimal
    kerf_kg: Decimal
    offcut_kg: Decimal
    reusable_kg: Decimal
    scrap_offcut_kg: Decimal
    clamp_kg: Decimal = Decimal(0)
    price: Decimal | None
    purchase_cost: Decimal | None
    cutting_price: Decimal | None = None
    cutting_cost: Decimal | None = None
    reusable_rate: Decimal
    reusable_credit: Decimal
    total_cost: Decimal | None
    supplier_url: HttpUrl | None = None
    cutting_service_url: HttpUrl | None = None


class StockProcurementReportDTO(BaseModel):
    assortment_id: int
    part_length_mm: Decimal
    facing_allowance_mm: Decimal
    blank_length_mm: Decimal
    saw_kerf_mm: Decimal
    clamp_allowance_mm: ReserveMM = Decimal(0)
    reusable_from_mm: Decimal | None
    selected: StockPurchaseSelectionDTO | None
    variants: list[StockProcurementVariantDTO]
