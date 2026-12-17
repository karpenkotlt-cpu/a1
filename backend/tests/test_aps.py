import math
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise

from fastapi.testclient import TestClient

from app.domain.dto.separate_cost import ChargedTimeDTO
from app.domain.engine.aps import (
    CAPACITY_ZONE_GREEN,
    CAPACITY_ZONE_RED,
    CAPACITY_ZONE_YELLOW,
    INTER_OPERATION_MINUTES,
    WORKING_MINUTES_PER_DAY,
    CapacityFund,
    capacity_zone,
    estimate_production_cycle,
    get_dynamic_margin_multiplier,
    project_group_loads,
)
from app.services.route_demo import RouteDemoDTO, ShaftDemoDTO
from tests.conftest import MANAGER_EMAIL, PASSWORD


def test_margin_multiplier_boundaries() -> None:
    # docx: <40% → 0.4-0.7; 40-80% → 1.0; 80-95% → 1.25-1.5; >95% → 1.8-2.5
    assert get_dynamic_margin_multiplier(0.0) == 0.55
    assert get_dynamic_margin_multiplier(39.9) == 0.55
    assert get_dynamic_margin_multiplier(40.0) == 1.0
    assert get_dynamic_margin_multiplier(80.0) == 1.0
    assert get_dynamic_margin_multiplier(80.1) == 1.35
    assert get_dynamic_margin_multiplier(95.0) == 1.35
    assert get_dynamic_margin_multiplier(95.1) == 2.0
    assert get_dynamic_margin_multiplier(100.0) == 2.0


def test_capacity_zone_boundaries() -> None:
    """Этап 3: светофор < 70 / 70–95 / > 95 для руководства."""
    assert capacity_zone(None) is None
    assert capacity_zone(0.0)[0] == CAPACITY_ZONE_GREEN
    assert capacity_zone(69.9)[0] == CAPACITY_ZONE_GREEN
    assert capacity_zone(70.0)[0] == CAPACITY_ZONE_YELLOW
    assert capacity_zone(95.0)[0] == CAPACITY_ZONE_YELLOW
    assert capacity_zone(95.1)[0] == CAPACITY_ZONE_RED
    code, title = capacity_zone(96.0)
    assert code == CAPACITY_ZONE_RED
    assert "Дефицит мощности" in title
    _, green_title = capacity_zone(30.0)
    assert "Мощности свободны" in green_title


def test_production_cycle_interop_and_cooperation() -> None:
    """Занятость = машинное время партии + ПЗВ + пролеживание; каждая
    внешняя услуга — +3 рабочих дня логистического плеча."""
    cycle = estimate_production_cycle(
        machine_time_per_unit_min=30.0,
        batch_size=20,
        setup_time_min=85.0,
        work_center_transitions=1,
        cooperation_services=1,
    )
    busy = 30.0 * 20 + 85.0 + INTER_OPERATION_MINUTES
    expected_days = math.ceil(busy / WORKING_MINUTES_PER_DAY) + 3.0
    assert cycle.inter_operation_minutes == INTER_OPERATION_MINUTES
    assert cycle.cooperation_lead_days == 3.0
    assert cycle.working_days == float(expected_days)


def test_production_cycle_without_extras() -> None:
    cycle = estimate_production_cycle(
        machine_time_per_unit_min=10.0,
        batch_size=1,
        setup_time_min=40.0,
        work_center_transitions=0,
        cooperation_services=0,
    )
    assert cycle.working_days == 1.0  # 50 мин → ceil до 1 рабочего дня
    assert cycle.cooperation_lead_days == 0.0


def test_group_load_preserves_partial_minutes_and_horizon_boundaries() -> None:
    events = [
        ChargedTimeDTO(
            title="Проход 1",
            setup_number=1,
            center_code="LATHE_1",
            minutes_per_part=Decimal("2.5"),
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="Наладка 1",
            setup_number=1,
            center_code="LATHE_1",
            is_setup=True,
            minutes_per_batch=Decimal("12"),
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="Проход 2",
            setup_number=2,
            center_code="LATHE_2",
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="Отрезка",
            setup_number=0,
            center_code="SAW",
            minutes_per_part=Decimal("1"),
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="Без ресурса",
            setup_number=2,
            center_code=None,
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="ОТК",
            center_code=None,
            minutes_per_part=Decimal("30"),
            operator_fraction=None,
        ),
    ]
    timestamp = datetime(2026, 11, 25, tzinfo=UTC)
    funds = {
        "TURNING": CapacityFund(30, Decimal("500"), Decimal("0"), timestamp),
        "SAWING": CapacityFund(14, Decimal("400"), Decimal("200"), timestamp),
    }
    group_codes = {"LATHE_1": "TURNING", "LATHE_2": "TURNING", "SAW": "SAWING"}
    result = project_group_loads(events, 20, 30, group_codes, funds)
    saw, turning = result.groups
    assert turning.center_codes == ["LATHE_1", "LATHE_2"]
    assert turning.known_batch_minutes == 62
    assert turning.added_minutes is None
    assert turning.before_percent == 0
    assert turning.after_percent is None
    assert turning.missing_times == ["Проход 2"]
    assert saw.added_minutes == 20
    assert saw.source_horizon_days == 14
    assert saw.fund_status == "different_horizon"
    assert saw.fund_minutes is None and saw.before_percent is None
    assert result.unassigned == ["Без ресурса"]
    assert result.bottleneck_group is None


def test_documented_demo_route_preserves_time_and_duplicate_names(
    client: TestClient,
) -> None:
    path = "/api/v1/route-demo/worm/1"
    assert client.get(path).status_code == 401
    login = client.post(
        "/api/v1/auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    demo = RouteDemoDTO.model_validate(response.json())
    assert demo.version == 1 and demo.batch_size == 20
    plan = demo.time_plan
    assert len(plan.intervals) == 17
    assert [interval.step_id for interval in plan.intervals] == [
        f"worm:{number:02d}" for number in range(1, 18)
    ]
    assert [norm.step_id for norm in demo.norms] == [
        interval.step_id for interval in plan.intervals
    ]
    assert plan.setup_minutes_batch == 168
    assert demo.time_per_unit_work_min == 221
    assert plan.work_minutes_batch / demo.batch_size == 221
    assert plan.intervals[0].start_min == 0
    assert all(
        before.end_min == after.start_min for before, after in pairwise(plan.intervals)
    )
    assert sum(interval.duration_min for interval in plan.intervals) == Decimal("229.4")
    assert (
        plan.intervals[-1].end_min
        == plan.time_per_unit_with_setup_min
        == Decimal("229.4")
    )
    assert [
        interval.step_id for interval in plan.intervals if interval.title == "Слесарная"
    ] == ["worm:09", "worm:16"]
    assert client.get(path, headers=headers).json() == response.json()


def test_shaft_demo_reproduces_priced_report_without_publishing_nsi(
    client: TestClient,
) -> None:
    path = "/api/v1/route-demo/t1/1"
    assert client.get(path).status_code == 401
    login = client.post(
        "/api/v1/auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    demo = ShaftDemoDTO.model_validate(response.json())
    assert demo.version == 1 and demo.material == "Сталь 45"
    assert demo.request.batch_size == 20 and demo.request.calculation_mode == "separate"
    result = demo.result
    assert result.report is not None
    shaft = result.report.stepped_shaft
    ledger = result.report.separate_cost
    assert shaft is not None and ledger is not None and not ledger.missing
    assert shaft.stock.purchase.length_mm == 86
    assert ledger.policy is not None and ledger.policy.version == 1
    assert ledger.norms is not None and ledger.norms.version == 1
    assert len(shaft.steps) == 7
    assert set(ledger.norms.steps) == {step.step_id for step in shaft.steps}
    assert set(ledger.norms.setups) == {step.setup_number for step in shaft.steps}
    for step in shaft.steps:
        assert step.assigned_resource is not None
        assert step.assigned_resource.center_code in ledger.profiles
    plan = ledger.time_plan
    assert plan is not None and plan.setup_minutes_batch == 24
    assert plan.intervals[-1].end_min == Decimal("18.7")
    assert result.price_per_part == ledger.price.unit == Decimal("504.24")
    assert result.batch_total_price == ledger.price.batch == Decimal("10084.76")
    batch_amounts = [
        line.amount.batch for line in ledger.lines if line.amount.batch is not None
    ]
    assert len(batch_amounts) == len(ledger.lines)
    assert sum(batch_amounts) == ledger.price.batch

    assert client.get("/api/v1/quotes", headers=headers).json() == []
    assert client.get("/api/v1/cost-policies", headers=headers).json() == []
    norms_path = f"/api/v1/shaft-cost-norms/{ledger.route_key}"
    assert client.get(norms_path, headers=headers).json() is None
    assert client.get(path, headers=headers).json() == response.json()
