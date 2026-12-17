from decimal import Decimal
from functools import lru_cache
from importlib.resources import files
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from app.domain.dto.calculation import CalculateRequestDTO, CalculationResultDTO
from app.domain.dto.quote import QuoteDecisionDTO
from app.domain.dto.separate_cost import ChargedTimeDTO, ShaftTimePlanDTO
from app.domain.engine.aps import plan_shaft_time

Minutes = Annotated[Decimal, Field(ge=0)]


class _RouteTimePreset(BaseModel):
    title: str
    version: Literal[1]
    batch_size: int = Field(ge=1)
    steps: list[tuple[str, str, str | None, Minutes, Minutes]] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_steps(self) -> "_RouteTimePreset":
        if len({step[0] for step in self.steps}) != len(self.steps):
            raise ValueError("Идентификаторы переходов должны различаться.")
        return self


class RouteDemoStepDTO(BaseModel):
    step_id: str
    minutes_per_part: Decimal
    setup_minutes_batch: Decimal


class RouteDemoDTO(BaseModel):
    title: str
    version: int
    batch_size: int
    time_per_unit_work_min: Decimal
    norms: list[RouteDemoStepDTO]
    time_plan: ShaftTimePlanDTO


class ShaftDemoDTO(BaseModel):
    title: str
    version: Literal[1]
    material: str
    request: CalculateRequestDTO
    result: CalculationResultDTO
    decision: QuoteDecisionDTO


@lru_cache(maxsize=1)
def shaft_demo() -> ShaftDemoDTO:
    payload = files("app.domain.presets").joinpath("t1-costing-v1.json")
    return ShaftDemoDTO.model_validate_json(payload.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def worm_route_demo() -> RouteDemoDTO:
    payload = files("app.domain.presets").joinpath("worm-route-v1.json")
    preset = _RouteTimePreset.model_validate_json(payload.read_text(encoding="utf-8"))
    events = []
    norms = []
    for step_id, title, center, setup, part in preset.steps:
        norms.append(
            RouteDemoStepDTO(
                step_id=step_id,
                minutes_per_part=part,
                setup_minutes_batch=setup,
            )
        )
        events.append(
            ChargedTimeDTO(
                step_id=step_id,
                title=title,
                center_code=center,
                minutes_per_part=part,
                operator_fraction=None,
            )
        )
        if setup:
            events.append(
                ChargedTimeDTO(
                    step_id=step_id,
                    title=title,
                    center_code=center,
                    is_setup=True,
                    minutes_per_batch=setup,
                    operator_fraction=None,
                )
            )
    plan = plan_shaft_time(events, preset.batch_size, cooperation_services=0)
    if plan is None:
        raise ValueError("Для демонстрационного маршрута нужны полные нормы времени.")
    return RouteDemoDTO(
        title=preset.title,
        version=preset.version,
        batch_size=preset.batch_size,
        time_per_unit_work_min=plan.work_minutes_batch / preset.batch_size,
        norms=norms,
        time_plan=plan,
    )
