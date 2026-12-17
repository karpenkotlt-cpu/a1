from datetime import date
from functools import lru_cache
from importlib.resources import files
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, Field


class PlanningSourceDTO(BaseModel):
    title: str
    url: AnyHttpUrl


class PlanningEntryDTO(BaseModel):
    field: str
    value: str | None
    application: str
    sources: list[PlanningSourceDTO] = Field(default_factory=list)


class PlanningSectionDTO(BaseModel):
    title: str
    entries: list[PlanningEntryDTO] = Field(min_length=1)


class T1PlanningPresetDTO(BaseModel):
    version: Literal[1]
    reviewed_on: date
    region: str
    material: str
    batch_size: int = Field(ge=1)
    sections: list[PlanningSectionDTO] = Field(min_length=1)


@lru_cache(maxsize=1)
def t1_planning_preset() -> T1PlanningPresetDTO:
    source = files("app.domain.presets").joinpath("t1-planning-ru-2026-v1.json")
    return T1PlanningPresetDTO.model_validate_json(source.read_text(encoding="utf-8"))
