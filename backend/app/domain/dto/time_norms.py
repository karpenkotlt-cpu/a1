from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

TimeSource = Literal[
    "trajectory",
    "measurement",
    "published_norm",
    "q_s_estimate",
    "manual_confirmation",
    "rule_estimate",
]


class TimeSourceDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: TimeSource
    reference: str = Field(min_length=1, max_length=200)


class SpecialToolBasisDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["manufacture", "amortization"]
    reference: str = Field(min_length=1, max_length=200)


class TrajectorySegmentDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["cutting", "approach_exit", "rapid"]
    length_mm: Decimal = Field(gt=0)
    feed_mm_min: Decimal = Field(gt=0)
    passes: int = Field(default=1, ge=1)

    def minutes(self) -> Decimal:
        return self.length_mm * self.passes / self.feed_mm_min


class TrajectoryTimingDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segments: Annotated[
        list[TrajectorySegmentDTO], Field(min_length=1, max_length=1000)
    ]
    tool_change_minutes_per_part: Decimal = Field(default=Decimal(0), ge=0)
    inspection_minutes_per_part: Decimal = Field(default=Decimal(0), ge=0)

    def minutes_per_part(self) -> Decimal:
        return (
            sum((segment.minutes() for segment in self.segments), Decimal(0))
            + self.tool_change_minutes_per_part
            + self.inspection_minutes_per_part
        )

    def cutting_minutes_per_part(self) -> Decimal:
        return sum(
            (
                segment.minutes()
                for segment in self.segments
                if segment.kind == "cutting"
            ),
            Decimal(0),
        )
