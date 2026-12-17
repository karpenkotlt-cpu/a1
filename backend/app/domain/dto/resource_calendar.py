from datetime import UTC
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

CalendarKind = Literal["shift", "occupied"]


class CalendarPeriodDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: AwareDatetime
    ends_at: AwareDatetime

    @model_validator(mode="after")
    def check_bounds(self) -> "CalendarPeriodDTO":
        try:
            self.starts_at = self.starts_at.astimezone(UTC)
            self.ends_at = self.ends_at.astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("Дата вне диапазона календаря.") from exc
        if self.ends_at <= self.starts_at:
            raise ValueError("Окончание интервала должно быть позже начала.")
        return self


class CalendarEntryUpdateDTO(CalendarPeriodDTO):
    model_config = ConfigDict(str_strip_whitespace=True)

    label: str | None = Field(default=None, max_length=160)


class CalendarEntryCreateDTO(CalendarEntryUpdateDTO):
    work_center_id: int = Field(gt=0)
    kind: CalendarKind


class CalendarEntryDTO(CalendarEntryCreateDTO):
    id: int
    booked_quote_id: int | None = None


class CalendarMinutesDTO(BaseModel):
    fund_minutes: Decimal | None
    occupied_minutes: Decimal | None


class CenterCalendarDTO(BaseModel):
    period: CalendarPeriodDTO
    minutes: CalendarMinutesDTO
    entries: list[CalendarEntryDTO]


class CenterCalendarLoadDTO(CalendarMinutesDTO):
    center_code: str
    work_center_group: str
    known_batch_minutes: Decimal | None
    added_minutes: Decimal | None
    before_percent: Decimal | None
    after_percent: Decimal | None
    missing_times: list[str]


class BatchCalendarLoadDTO(BaseModel):
    period: CalendarPeriodDTO
    centers: list[CenterCalendarLoadDTO]


class CalendarStepPlanDTO(BaseModel):
    step_id: str
    title: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    minutes: Decimal


class CalendarSeriesPlanDTO(BaseModel):
    first_part: int
    last_part: int
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    preparation_minutes: Decimal
    batch_minutes: Decimal
    steps: list[CalendarStepPlanDTO]


class CalendarSetupPlanDTO(BaseModel):
    setup_number: int
    center_code: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    preparation_minutes: Decimal
    batch_minutes: Decimal
    planned_parts: int
    series: list[CalendarSeriesPlanDTO]


class CalendarPlacementIssueDTO(BaseModel):
    setup_number: int
    center_code: str | None
    message: str
    required_minutes: Decimal | None = None
    remaining_parts: int | None = None


class QuoteCalendarPlanDTO(BaseModel):
    period: CalendarPeriodDTO
    planning_time: AwareDatetime
    horizon_days: int
    batch_size: int
    setups: list[CalendarSetupPlanDTO]
    issue: CalendarPlacementIssueDTO | None
    transfer_pause_minutes: Decimal
    manual_work_minutes: Decimal | None
    cooperation_lead_days: float
    plan_version: str = ""


class QuoteCalendarConfirmDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    earliest_start: AwareDatetime
    horizon_days: int = Field(ge=1, le=365)
    expected_plan_version: str = Field(pattern=r"^[0-9a-f]{64}$")


class QuoteCalendarBookingDTO(BaseModel):
    version: UUID
    created_at: AwareDatetime
    plan: QuoteCalendarPlanDTO
