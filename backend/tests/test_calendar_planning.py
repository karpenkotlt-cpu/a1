from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain.dto.resource_calendar import (
    CalendarEntryDTO,
    CalendarKind,
    CalendarPeriodDTO,
)
from app.domain.dto.route import (
    PlanStepDTO,
    PlanStepGeometryDTO,
    ResourceAssessment,
    ResourceCandidate,
)
from app.domain.dto.separate_cost import ChargedTimeDTO
from app.domain.engine.calendar_planning import plan_machine_setups


def local(hour: int, minute: int = 0, *, day: int = 25) -> datetime:
    # Самара UTC+04:00.
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC) - timedelta(hours=4)


def entry(
    identifier: int, kind: CalendarKind, start: datetime, end: datetime
) -> CalendarEntryDTO:
    return CalendarEntryDTO(
        id=identifier,
        work_center_id=1,
        kind=kind,
        starts_at=start,
        ends_at=end,
    )


def step(
    identifier: str, order: int, setup: int, code: str, previous: tuple[str, ...] = ()
) -> PlanStepDTO:
    available = ResourceCandidate(
        center_code=code, center_name=code, workholding="Патрон", tools=[]
    )
    return PlanStepDTO(
        step_id=identifier,
        step_order=order,
        operation_code="test",
        title=identifier,
        depends_on=previous,
        setup_number=setup,
        geometry=PlanStepGeometryDTO(
            z_start_mm=0,
            z_end_mm=1,
            diameter_mm=1,
            d_from_mm=None,
            d_to_mm=None,
            zone_segments=(),
            cut_zones=[],
        ),
        time_status="confirmed",
        resources=ResourceAssessment(status="compatible", candidates=[available]),
        assigned_resource=available,
    )


def norm(
    operation: PlanStepDTO, code: str, minutes: str, *, setup: bool = False
) -> ChargedTimeDTO:
    return ChargedTimeDTO(
        step_id=operation.step_id,
        setup_number=operation.setup_number,
        is_setup=setup,
        title=operation.title,
        center_code=code,
        minutes_per_part=None if setup else Decimal(minutes),
        minutes_per_batch=Decimal(minutes) if setup else None,
        operator_fraction=None,
    )


def test_first_free_placement_keeps_setup_whole_and_counts_receiver_shift_pause() -> (
    None
):
    saw = step("Отрезка", 10, 0, "SAW")
    rough = step("Черновое точение", 15, 1, "TURN", (saw.step_id,))
    finish = step("Чистовое точение", 20, 1, "TURN", (rough.step_id,))
    calendar = {
        "SAW": [
            entry(1, "shift", local(8), local(12)),
            entry(2, "occupied", local(8), local(9)),
        ],
        "TURN": [
            entry(3, "shift", local(8), local(12)),
            entry(4, "shift", local(13), local(17)),
            entry(5, "occupied", local(16), local(16, 20)),
        ],
    }
    norms = [
        norm(saw, "SAW", "6"),
        norm(saw, "SAW", "12", setup=True),
        norm(rough, "TURN", "0.5001"),
        norm(rough, "TURN", "12", setup=True),
        norm(finish, "TURN", "0.4"),
    ]
    plan, issue = plan_machine_setups(
        [saw, rough, finish],
        norms,
        20,
        CalendarPeriodDTO(starts_at=local(8), ends_at=local(18)),
        calendar,
        Decimal("240"),
    )
    assert issue is None
    first, second = plan
    assert (first.starts_at, first.ends_at) == (local(9), local(11, 12))
    assert first.batch_minutes == 132
    assert second.starts_at == local(16, 20)
    assert second.preparation_minutes == 12 and second.batch_minutes == Decimal(
        "30.002"
    )
    assert len(second.series) == 1
    assert second.series[0].steps[0].starts_at == local(16, 32)
    assert second.series[0].steps[0].ends_at == second.series[0].steps[1].starts_at
    assert second.ends_at == local(16, 50) + timedelta(milliseconds=120)


def test_places_whole_parts_across_free_windows_and_keeps_partial_progress() -> None:
    turning = step("Точение", 10, 1, "TURN")
    timing = [norm(turning, "TURN", "6"), norm(turning, "TURN", "12", setup=True)]
    period = CalendarPeriodDTO(starts_at=local(8), ends_at=local(12))
    shifts = [
        entry(1, "shift", local(8), local(9)),
        entry(2, "shift", local(9), local(12)),
    ]
    plan, issue = plan_machine_setups(
        [turning], timing, 20, period, {"TURN": shifts}, Decimal("240")
    )
    assert issue is None
    assert (plan[0].starts_at, plan[0].ends_at) == (local(8), local(10, 12))
    blocked = shifts + [entry(3, "occupied", local(9), local(10, 30))]
    plan, issue = plan_machine_setups(
        [turning], timing, 20, period, {"TURN": blocked}, Decimal("240")
    )
    assert issue is None
    assert plan[0].planned_parts == 20
    assert plan[0].batch_minutes == 132
    first, second = plan[0].series
    assert (first.first_part, first.last_part) == (1, 8)
    assert (second.first_part, second.last_part) == (9, 20)
    assert first.preparation_minutes == 12 and second.preparation_minutes == 0
    assert first.ends_at == local(9)
    assert (second.starts_at, second.ends_at) == (local(10, 30), local(11, 42))

    later = step("Следующий установ", 15, 2, "TURN", (turning.step_id,))
    later_timing = timing + [
        norm(later, "TURN", "1"),
        norm(later, "TURN", "12", setup=True),
    ]
    filled = blocked + [entry(4, "occupied", local(11, 30), local(12))]
    plan, issue = plan_machine_setups(
        [turning, later], later_timing, 20, period, {"TURN": filled}, Decimal("240")
    )
    assert len(plan) == 1 and plan[0].planned_parts == 18
    assert issue is not None and issue.remaining_parts == 2
    assert issue.required_minutes == 12


def test_missing_norm_stops_later_placements_but_keeps_preceding_setup() -> None:
    saw = step("Отрезка", 10, 0, "SAW")
    turning = step("Точение", 15, 1, "TURN", (saw.step_id,))
    times = [
        norm(saw, "SAW", "6"),
        norm(saw, "SAW", "12", setup=True),
        norm(turning, "TURN", "12", setup=True),
    ]
    plan, issue = plan_machine_setups(
        [saw, turning],
        times,
        20,
        CalendarPeriodDTO(starts_at=local(8), ends_at=local(17)),
        {"SAW": [entry(1, "shift", local(8), local(12))], "TURN": []},
        Decimal("240"),
    )
    assert len(plan) == 1 and plan[0].setup_number == 0
    assert issue is not None and issue.setup_number == 1
    assert issue.required_minutes is None and "Тшт" in issue.message
