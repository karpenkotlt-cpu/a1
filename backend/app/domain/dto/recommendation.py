from typing import Literal

from pydantic import BaseModel

ReportSection = Literal[
    "totals",
    "passport",
    "material",
    "costs",
    "time",
    "route",
    "cutting_modes",
    "drawing",
    "recommendations",
]


class RecommendationDTO(BaseModel):
    code: str
    section: ReportSection
    action: str
    reason: str
    step_id: str | None = None
    variant_id: str | None = None
