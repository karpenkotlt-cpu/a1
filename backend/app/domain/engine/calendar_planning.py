from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from itertools import groupby

from app.domain.dto.resource_calendar import (
    CalendarEntryDTO,
    CalendarPeriodDTO,
    CalendarPlacementIssueDTO,
    CalendarSeriesPlanDTO,
    CalendarSetupPlanDTO,
    CalendarStepPlanDTO,
)
from app.domain.dto.route import PlanStepDTO
from app.domain.dto.separate_cost import ChargedTimeDTO

MICROSECOND = timedelta(microseconds=1)
MICROSECONDS_PER_MINUTE = 60_000_000
ZERO = Decimal("0")


@dataclass(frozen=True)
class CalendarWindow:
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class CenterAvailability:
    shifts: list[CalendarWindow]
    free: list[CalendarWindow]


@dataclass(frozen=True)
class SetupTimes:
    preparation: Decimal
    steps: list[tuple[PlanStepDTO, Decimal]]

    @property
    def minutes_per_part(self) -> Decimal:
        return sum((minutes for _, minutes in self.steps), ZERO)


def _merge_windows(
    entries: Iterable[CalendarEntryDTO], period: CalendarPeriodDTO
) -> list[CalendarWindow]:
    windows: list[CalendarWindow] = []
    for entry in sorted(entries, key=lambda row: row.starts_at):
        start = max(period.starts_at, entry.starts_at)
        end = min(period.ends_at, entry.ends_at)
        if end <= start:
            continue
        if windows and windows[-1].ends_at >= start:
            previous = windows[-1]
            windows[-1] = CalendarWindow(previous.starts_at, max(previous.ends_at, end))
        else:
            windows.append(CalendarWindow(start, end))
    return windows


def _center_availability(
    entries: Sequence[CalendarEntryDTO], period: CalendarPeriodDTO
) -> CenterAvailability:
    shifts = _merge_windows((row for row in entries if row.kind == "shift"), period)
    occupied = iter(
        _merge_windows((row for row in entries if row.kind == "occupied"), period)
    )
    blocked = next(occupied, None)
    free = []
    for shift in shifts:
        start = shift.starts_at
        while blocked and blocked.ends_at <= start:
            blocked = next(occupied, None)
        while blocked and blocked.starts_at < shift.ends_at:
            if blocked.starts_at > start:
                free.append(CalendarWindow(start, blocked.starts_at))
            start = max(start, blocked.ends_at)
            if start >= shift.ends_at:
                break
            blocked = next(occupied, None)
        if start < shift.ends_at:
            free.append(CalendarWindow(start, shift.ends_at))
    return CenterAvailability(shifts=shifts, free=free)


def _microseconds(minutes: Decimal) -> int:
    return int(
        (minutes * MICROSECONDS_PER_MINUTE).to_integral_value(rounding=ROUND_CEILING)
    )


def _after_pause(
    start: datetime, pause: Decimal, shifts: Sequence[CalendarWindow]
) -> datetime | None:
    remaining = _microseconds(pause)
    if not remaining:
        return start
    for shift in shifts:
        cursor = max(start, shift.starts_at)
        available = max(0, (shift.ends_at - cursor) // MICROSECOND)
        if remaining <= available:
            return cursor + timedelta(microseconds=remaining)
        remaining -= available
    return None


def _norms_for_setup(
    members: Sequence[PlanStepDTO],
    center_code: str,
    preparation: ChargedTimeDTO | None,
    step_times: Mapping[str, ChargedTimeDTO],
) -> SetupTimes:
    if (
        preparation is None
        or preparation.minutes_per_batch is None
        or preparation.minutes_per_batch < 0
        or preparation.center_code != center_code
    ):
        raise ValueError("Для установа требуется Тпз на назначенном станке.")
    steps = []
    for step in members:
        norm = step_times.get(step.step_id)
        if (
            norm is None
            or norm.setup_number != step.setup_number
            or norm.center_code != center_code
            or norm.minutes_per_part is None
            or norm.minutes_per_part < 0
        ):
            raise ValueError(f"Для перехода «{step.title}» требуется Тшт.")
        steps.append((step, norm.minutes_per_part))
    return SetupTimes(preparation.minutes_per_batch, steps)


def _series_with_times(
    times: SetupTimes,
    start: datetime,
    preparation: Decimal,
    first_part: int,
    quantity: int,
) -> CalendarSeriesPlanDTO:
    cursor = start + timedelta(microseconds=_microseconds(preparation))
    steps = []
    for step, norm in times.steps:
        minutes = norm * quantity
        end = cursor + timedelta(microseconds=_microseconds(minutes))
        steps.append(
            CalendarStepPlanDTO(
                step_id=step.step_id,
                title=step.title,
                starts_at=cursor,
                ends_at=end,
                minutes=minutes,
            )
        )
        cursor = end
    return CalendarSeriesPlanDTO(
        first_part=first_part,
        last_part=first_part + quantity - 1,
        starts_at=start,
        ends_at=cursor,
        preparation_minutes=preparation,
        batch_minutes=preparation + times.minutes_per_part * quantity,
        steps=steps,
    )


def _place_setup_series(
    times: SetupTimes,
    earliest: datetime,
    batch_size: int,
    free: Sequence[CalendarWindow],
) -> list[CalendarSeriesPlanDTO]:
    part_us = sum(_microseconds(minutes) for _, minutes in times.steps)
    if not part_us and not times.preparation:
        return [_series_with_times(times, earliest, ZERO, 1, batch_size)]
    result: list[CalendarSeriesPlanDTO] = []
    remaining = batch_size
    for window in free:
        start = max(earliest, window.starts_at)
        preparation = ZERO if result else times.preparation
        available = (window.ends_at - start) // MICROSECOND - _microseconds(preparation)
        if available < 0:
            continue
        quantity = min(remaining, available // part_us) if part_us else remaining
        if not quantity:
            continue
        result.append(
            _series_with_times(
                times, start, preparation, batch_size - remaining + 1, quantity
            )
        )
        remaining -= quantity
        if not remaining:
            break
    return result


def plan_machine_setups(
    route: Sequence[PlanStepDTO],
    timings: Sequence[ChargedTimeDTO],
    batch_size: int,
    period: CalendarPeriodDTO,
    entries_by_center: Mapping[str, Sequence[CalendarEntryDTO]],
    transfer_pause_minutes: Decimal,
) -> tuple[list[CalendarSetupPlanDTO], CalendarPlacementIssueDTO | None]:
    step_times = {
        row.step_id: row for row in timings if not row.is_setup and row.step_id
    }
    preparations = {row.setup_number: row for row in timings if row.is_setup}
    availability = {
        code: _center_availability(entries, period)
        for code, entries in entries_by_center.items()
    }
    result: list[CalendarSetupPlanDTO] = []
    completed: set[str] = set()
    planned_setups: set[int] = set()
    earliest = period.starts_at
    previous_center = None
    ordered = sorted(route, key=lambda step: step.step_order)
    for setup_id, group in groupby(ordered, key=lambda step: step.setup_number):
        members = list(group)
        assigned = members[0].assigned_resource
        code = assigned.center_code if assigned else None
        issue = CalendarPlacementIssueDTO(
            setup_number=setup_id, center_code=code, message=""
        )
        if setup_id in planned_setups:
            issue.message = "Переходы одного установа должны идти подряд."
            return result, issue
        for member in members:
            if member.step_id in completed or not completed.issuperset(
                member.depends_on
            ):
                issue.message = f"Проверьте предшественников перехода «{member.title}»."
                return result, issue
            completed.add(member.step_id)
        if code is None or any(
            member.assigned_resource is None
            or member.assigned_resource.center_code != code
            for member in members
        ):
            issue.message = "Назначьте один станок всем переходам установа."
            return result, issue
        if code not in availability:
            issue.message = f"Станок {code} недоступен в действующем парке."
            return result, issue
        try:
            times = _norms_for_setup(
                members, code, preparations.get(setup_id), step_times
            )
        except ValueError as error:
            issue.message = str(error)
            return result, issue

        issue.required_minutes = times.preparation + times.minutes_per_part * batch_size
        issue.remaining_parts = batch_size
        calendar = availability[code]
        if issue.required_minutes and not calendar.shifts:
            issue.message = "Для станка отсутствуют смены на выбранный период."
            return result, issue
        ready: datetime | None = earliest
        if previous_center is not None and previous_center != code:
            ready = _after_pause(earliest, transfer_pause_minutes, calendar.shifts)
        if ready is None:
            issue.message = "В оставшихся сменах не помещается межоперационная пауза."
            return result, issue
        series = _place_setup_series(times, ready, batch_size, calendar.free)
        planned_parts = 0
        if series:
            planned_parts = series[-1].last_part
            result.append(
                CalendarSetupPlanDTO(
                    setup_number=setup_id,
                    center_code=code,
                    starts_at=series[0].starts_at,
                    ends_at=series[-1].ends_at,
                    preparation_minutes=sum(
                        (row.preparation_minutes for row in series), ZERO
                    ),
                    batch_minutes=sum((row.batch_minutes for row in series), ZERO),
                    planned_parts=planned_parts,
                    series=series,
                )
            )
        if planned_parts < batch_size:
            issue.remaining_parts = batch_size - planned_parts
            issue.required_minutes = (
                times.preparation if not series else ZERO
            ) + times.minutes_per_part * issue.remaining_parts
            issue.message = (
                "В выбранном периоде не хватило свободных окон для всей партии."
            )
            return result, issue
        planned_setups.add(setup_id)
        earliest = series[-1].ends_at
        previous_center = code
    return result, None
