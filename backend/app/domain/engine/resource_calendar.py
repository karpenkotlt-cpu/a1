from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

from app.domain.dto.resource_calendar import (
    CalendarEntryDTO,
    CalendarMinutesDTO,
    CalendarPeriodDTO,
)

SHOP_TIME_ZONE = timezone(timedelta(hours=4))


def calendar_period(
    horizon_days: int, from_date: date | None = None
) -> CalendarPeriodDTO:
    date_from = from_date or datetime.now(SHOP_TIME_ZONE).date()
    starts_at = datetime.combine(date_from, time.min, tzinfo=SHOP_TIME_ZONE)
    return CalendarPeriodDTO(
        starts_at=starts_at, ends_at=starts_at + timedelta(days=horizon_days)
    )


def calendar_minutes(
    period: CalendarPeriodDTO, entries: Iterable[CalendarEntryDTO]
) -> CalendarMinutesDTO:
    fund = Decimal("0")
    occupied = Decimal("0")
    for entry in entries:
        start = max(period.starts_at, entry.starts_at)
        end = min(period.ends_at, entry.ends_at)
        if end <= start:
            continue
        minutes = Decimal(str((end - start).total_seconds())) / 60
        if entry.kind == "shift":
            fund += minutes
        else:
            occupied += minutes
    return CalendarMinutesDTO(
        fund_minutes=fund if fund else None,
        occupied_minutes=occupied if fund else None,
    )


def covered_by_shifts(
    period: CalendarPeriodDTO, shifts: Iterable[CalendarPeriodDTO]
) -> bool:
    covered_until = period.starts_at
    for shift in sorted(shifts, key=lambda row: row.starts_at):
        if shift.starts_at > covered_until:
            return False
        covered_until = max(covered_until, shift.ends_at)
        if covered_until >= period.ends_at:
            return True
    return False


def in_utc(value: datetime) -> datetime:
    # SQLite в тестах возвращает сохранённое время без смещения.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
