from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

DrawingMediaType = Literal["image/jpeg", "image/png"]
Deviation = Annotated[Decimal, Field(max_digits=9, decimal_places=4)]
DrawingCoordinate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
MAX_DRAWING_ZONES = 50


class DrawingBoxDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    left: DrawingCoordinate
    top: DrawingCoordinate
    right: DrawingCoordinate
    bottom: DrawingCoordinate

    @model_validator(mode="after")
    def check_area(self) -> "DrawingBoxDTO":
        if self.left >= self.right or self.top >= self.bottom:
            raise ValueError("Область чертежа должна иметь положительную площадь.")
        return self


class DrawingOcrSourceDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=240)
    box: DrawingBoxDTO


class DrawingRequirementDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    zone: str = Field(min_length=1, max_length=120)
    nominal_mm: Decimal | None = Field(
        default=None, gt=0, max_digits=10, decimal_places=4
    )
    lower_deviation_mm: Deviation | None = None
    upper_deviation_mm: Deviation | None = None
    roughness_ra: Decimal | None = Field(
        default=None, gt=0, max_digits=7, decimal_places=4
    )
    hardness: str | None = Field(default=None, min_length=1, max_length=80)
    note: str | None = Field(default=None, min_length=1, max_length=500)
    source: DrawingOcrSourceDTO | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        if self.source is None:
            result.pop("source", None)
        return result

    @model_validator(mode="after")
    def check_values(self) -> "DrawingRequirementDTO":
        lower, upper = self.lower_deviation_mm, self.upper_deviation_mm
        if lower is not None and upper is not None and lower > upper:
            raise ValueError("Нижнее отклонение больше верхнего.")
        if all(
            value is None
            for value in (
                self.nominal_mm,
                lower,
                upper,
                self.roughness_ra,
                self.hardness,
                self.note,
            )
        ):
            raise ValueError("Укажите хотя бы одно требование для зоны.")
        return self


class DrawingRequirementsUpdateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: UUID | None = None
    zones: list[DrawingRequirementDTO] = Field(max_length=MAX_DRAWING_ZONES)


class DrawingRecognitionDTO(BaseModel):
    zones: list[DrawingRequirementDTO] = Field(max_length=MAX_DRAWING_ZONES)


class DrawingRequirementsDTO(BaseModel):
    version: UUID
    zones: list[DrawingRequirementDTO]
    confirmed_at: datetime
    confirmed_by: str


class DrawingMetadataDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    media_type: DrawingMediaType
    size_bytes: int
    width: int
    height: int
    sha256: str
    created_at: datetime


class DrawingReadDTO(DrawingMetadataDTO):
    confirmed_requirements: DrawingRequirementsDTO | None = None
