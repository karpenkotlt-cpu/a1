"""APS: динамическое ценообразование и производственный цикл заказа.

Ценообразование (Docx): U < 40% → 0.4-0.7 (Marginal Costing, простой);
40-80% → 1.0 (Target Costing); 80-95% → 1.25-1.5; > 95% → 1.8-2.5 (Surge).
Узкое место маршрута = max(Ugroup) по всем группам станков маршрута.

Этап 3 (ТЭО/Go-No-Go): реалистичный календарь производства —
межоперационное пролеживание между рабочими центрами, логистическое
плечо внешней кооперации и светофор загрузки для руководства.
"""

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import pairwise

from app.domain.dto.capacity import BatchCapacityDTO, GroupCapacityDTO
from app.domain.dto.resource_calendar import (
    BatchCalendarLoadDTO,
    CalendarEntryDTO,
    CalendarPeriodDTO,
    CenterCalendarLoadDTO,
)
from app.domain.dto.separate_cost import (
    ChargedTimeDTO,
    ShaftTimeIntervalDTO,
    ShaftTimePlanDTO,
)
from app.domain.engine.resource_calendar import calendar_minutes

# --- Производственный цикл (Этап 3) ---
WORKING_MINUTES_PER_DAY = 480.0  # одна смена × 8 рабочих часов
INTER_OPERATION_MINUTES = 240.0  # +4 раб. часа на переход между РЦ
COOPERATION_LEAD_DAYS = 3.0  # рабочих дня на внешнюю услугу (термо/гальваника)

CAPACITY_ZONE_GREEN = "GREEN"
CAPACITY_ZONE_YELLOW = "YELLOW"
CAPACITY_ZONE_RED = "RED"

CAPACITY_ZONE_TITLES: dict[str, str] = {
    CAPACITY_ZONE_GREEN: "Мощности свободны (Зеленая зона)",
    CAPACITY_ZONE_YELLOW: "Высокая загрузка участка (Желтая зона)",
    CAPACITY_ZONE_RED: (
        "Дефицит мощности / Требуется сверхурочная смена или кооперация (Красная зона)"
    ),
}


def get_dynamic_margin_multiplier(utilization_percent: float) -> float:
    if utilization_percent < 40.0:
        return 0.55
    if utilization_percent <= 80.0:
        return 1.0
    if utilization_percent <= 95.0:
        return 1.35
    return 2.0


@dataclass(frozen=True)
class ProductionCycle:
    """Календарная оценка производства партии (в рабочих днях)."""

    machine_minutes_batch: float
    setup_minutes: float
    inter_operation_minutes: float
    work_center_transitions: int
    cooperation_services: int
    cooperation_lead_days: float
    working_days: float


def capacity_zone(
    utilization_percent: float | None,
) -> tuple[str, str] | None:
    """Светофор мощности для руководства: (код зоны, сообщение).

    < 70% — зеленая; 70–95% — желтая; > 95% — красная.
    None (справочник APS не настроен) — светофор не выводится.
    """
    if utilization_percent is None:
        return None
    if utilization_percent < 70.0:
        zone = CAPACITY_ZONE_GREEN
    elif utilization_percent <= 95.0:
        zone = CAPACITY_ZONE_YELLOW
    else:
        zone = CAPACITY_ZONE_RED
    return zone, CAPACITY_ZONE_TITLES[zone]


def estimate_production_cycle(
    *,
    machine_time_per_unit_min: float,
    batch_size: int,
    setup_time_min: float,
    work_center_transitions: int,
    cooperation_services: int,
) -> ProductionCycle:
    """Производственный цикл партии в рабочих днях.

    Занятость = машинное время партии + ПЗВ + межоперационное
    пролеживание (+4 раб. часа на каждый переход между разными
    рабочими центрами); календарь — одна смена (480 мин/день).
    Каждая внешняя услуга кооперации добавляет логистическое плечо
    +3 рабочих дня (отправка/термообработка/гальваника/возврат).
    """
    machine_minutes = machine_time_per_unit_min * batch_size
    inter_minutes = max(0, work_center_transitions) * INTER_OPERATION_MINUTES
    coop_days = max(0, cooperation_services) * COOPERATION_LEAD_DAYS
    busy_minutes = machine_minutes + setup_time_min + inter_minutes
    working_days = math.ceil(busy_minutes / WORKING_MINUTES_PER_DAY) + coop_days
    return ProductionCycle(
        machine_minutes_batch=round(machine_minutes, 3),
        setup_minutes=round(setup_time_min, 3),
        inter_operation_minutes=inter_minutes,
        work_center_transitions=max(0, work_center_transitions),
        cooperation_services=max(0, cooperation_services),
        cooperation_lead_days=coop_days,
        working_days=float(working_days),
    )


def plan_shaft_time(
    route_times: Sequence[ChargedTimeDTO],
    batch_size: int,
    cooperation_services: int,
) -> ShaftTimePlanDTO | None:
    """Тпз относится к первому переходу установа. Границы идут по времени партии."""
    setup_by_step: dict[str, Decimal] = {}
    for event in route_times:
        if event.is_setup:
            if event.step_id is None or event.minutes_per_batch is None:
                return None
            setup_by_step[event.step_id] = event.minutes_per_batch

    unit_minutes = Decimal("0")
    end_batch = Decimal("0")
    intervals: list[ShaftTimeIntervalDTO] = []
    centers: list[str] = []
    for event in route_times:
        if event.is_setup:
            continue
        if event.step_id is None or event.minutes_per_part is None:
            return None
        if event.setup_number is not None and event.center_code is None:
            return None
        if event.center_code is not None:
            centers.append(event.center_code)
        unit_minutes += event.minutes_per_part
        setup = setup_by_step.get(event.step_id, Decimal("0"))
        duration_batch = event.minutes_per_part * batch_size + setup
        start_batch = end_batch
        end_batch += duration_batch
        intervals.append(
            ShaftTimeIntervalDTO(
                step_id=event.step_id,
                title=event.title,
                center_code=event.center_code,
                start_min=start_batch / batch_size,
                end_min=end_batch / batch_size,
                duration_min=duration_batch / batch_size,
            )
        )
    if not intervals:
        return None

    setup_minutes = sum(setup_by_step.values(), Decimal("0"))
    transitions = sum(before != after for before, after in pairwise(centers))
    cycle = estimate_production_cycle(
        machine_time_per_unit_min=float(unit_minutes),
        batch_size=batch_size,
        setup_time_min=float(setup_minutes),
        work_center_transitions=transitions,
        cooperation_services=cooperation_services,
    )
    return ShaftTimePlanDTO(
        intervals=intervals,
        time_per_unit_with_setup_min=intervals[-1].end_min,
        work_minutes_batch=unit_minutes * batch_size,
        setup_minutes_batch=setup_minutes,
        workday_minutes=WORKING_MINUTES_PER_DAY,
        work_center_transitions=cycle.work_center_transitions,
        pause_per_transition_minutes=INTER_OPERATION_MINUTES,
        inter_operation_minutes=cycle.inter_operation_minutes,
        cooperation_lead_days=cycle.cooperation_lead_days,
        working_days=cycle.working_days,
    )


@dataclass(frozen=True)
class CapacityFund:
    horizon_days: int
    total_fund_minutes: Decimal
    scheduled_minutes: Decimal
    last_updated: datetime


def _batch_minutes(
    events: Sequence[ChargedTimeDTO], batch_size: int
) -> tuple[Decimal | None, list[str]]:
    known = []
    missing = []
    for event in events:
        if event.is_setup:
            minutes = event.minutes_per_batch
        else:
            minutes = event.minutes_per_part
            if minutes is not None:
                minutes *= batch_size
        if minutes is None:
            missing.append(event.title)
        else:
            known.append(minutes)
    return sum(known, Decimal("0")) if known else None, missing


def project_group_loads(
    route_times: Sequence[ChargedTimeDTO],
    batch_size: int,
    horizon_days: int,
    center_groups: Mapping[str, str],
    funds: Mapping[str, CapacityFund],
) -> BatchCapacityDTO:
    assigned: dict[str, list[ChargedTimeDTO]] = defaultdict(list)
    unassigned = []
    for event in route_times:
        group = center_groups.get(event.center_code or "")
        if group:
            assigned[group].append(event)
        elif event.setup_number is not None or event.center_code is not None:
            unassigned.append(event.title)

    rows = []
    for group, events in sorted(assigned.items()):
        known, missing = _batch_minutes(events, batch_size)
        row = GroupCapacityDTO(
            work_center_group=group,
            center_codes=sorted(
                {event.center_code for event in events if event.center_code}
            ),
            fund_status="missing",
            known_batch_minutes=known,
            missing_times=missing,
        )
        row.added_minutes = None if missing else row.known_batch_minutes
        source = funds.get(group)
        if source:
            row.source_horizon_days = source.horizon_days
            row.source_updated_at = source.last_updated
            if source.horizon_days != horizon_days:
                row.fund_status = "different_horizon"
            elif source.total_fund_minutes > 0:
                row.fund_status = "available"
                row.fund_minutes = source.total_fund_minutes
                row.scheduled_minutes = source.scheduled_minutes
                row.before_percent = (
                    source.scheduled_minutes / source.total_fund_minutes * 100
                )
                if row.added_minutes is not None:
                    row.after_percent = (
                        (source.scheduled_minutes + row.added_minutes)
                        / source.total_fund_minutes
                        * 100
                    )
        rows.append(row)

    loads = {
        row.work_center_group: row.after_percent
        for row in rows
        if row.after_percent is not None
    }
    bottleneck = (
        max(loads, key=loads.__getitem__)
        if loads and len(loads) == len(rows) and not unassigned
        else None
    )
    return BatchCapacityDTO(
        horizon_days=horizon_days,
        groups=rows,
        unassigned=unassigned,
        bottleneck_group=bottleneck,
    )


def project_calendar_loads(
    route_times: Sequence[ChargedTimeDTO],
    batch_size: int,
    period: CalendarPeriodDTO,
    center_groups: Mapping[str, str],
    entries_by_center: Mapping[str, Sequence[CalendarEntryDTO]],
) -> BatchCalendarLoadDTO | None:
    if not entries_by_center:
        return None
    assigned: dict[str, list[ChargedTimeDTO]] = defaultdict(list)
    for event in route_times:
        if event.center_code and event.center_code in center_groups:
            assigned[event.center_code].append(event)

    centers = []
    for code, events in sorted(assigned.items()):
        known, missing = _batch_minutes(events, batch_size)
        added = None if missing else known
        minutes = calendar_minutes(period, entries_by_center.get(code, ()))
        fund, occupied = minutes.fund_minutes, minutes.occupied_minutes
        before = after = None
        if fund is not None and occupied is not None:
            before = occupied / fund * 100
            if added is not None:
                after = (occupied + added) / fund * 100
        centers.append(
            CenterCalendarLoadDTO(
                center_code=code,
                work_center_group=center_groups[code],
                fund_minutes=fund,
                occupied_minutes=occupied,
                known_batch_minutes=known,
                added_minutes=added,
                before_percent=before,
                after_percent=after,
                missing_times=missing,
            )
        )
    return BatchCalendarLoadDTO(period=period, centers=centers)
