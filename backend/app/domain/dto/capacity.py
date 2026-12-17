from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.domain.dto.resource_calendar import BatchCalendarLoadDTO

DEFAULT_CAPACITY_HORIZON_DAYS = 30


class GroupCapacityDTO(BaseModel):
    work_center_group: str
    center_codes: list[str]
    source_horizon_days: int | None = None
    source_updated_at: datetime | None = None
    fund_status: Literal["available", "missing", "different_horizon"]
    fund_minutes: Decimal | None = None
    scheduled_minutes: Decimal | None = None
    known_batch_minutes: Decimal | None = None
    added_minutes: Decimal | None = None
    before_percent: Decimal | None = None
    after_percent: Decimal | None = None
    missing_times: list[str]


class BatchCapacityDTO(BaseModel):
    horizon_days: int
    groups: list[GroupCapacityDTO]
    unassigned: list[str]
    bottleneck_group: str | None = None
    calendar: BatchCalendarLoadDTO | None = None
