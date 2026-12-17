from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from importlib import import_module
from math import hypot, isclose
from uuid import UUID

from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from app.db.models import ToolRegistryItem
from app.db.session import get_session
from app.domain.dto.route import ProcessCapability
from app.domain.dto.separate_cost import StepTimeNormDTO
from app.domain.dto.time_norms import (
    TimeSourceDTO,
    TrajectorySegmentDTO,
    TrajectoryTimingDTO,
)
from app.domain.dto.tool_basket import ToolItemUseDTO
from app.domain.dto.tool_registry import TOOL_REGISTRY_CODE, ToolRegistryItemDTO
from app.domain.engine.costing import (
    DrillingBand,
    FeatureCostingEngine,
    MasterDataRates,
    OperationRates,
    RouteDrilling,
    ToolBasketRate,
    ZoneRate,
    _route_drilling,
)
from app.domain.engine.geometry import RoundStock, net_metrics
from app.domain.engine.process_planner import OperationRequirements
from app.domain.engine.route_resources import (
    CenterCapability,
    assess_operation,
    check_shared_setup,
)
from app.domain.engine.separate_costing import (
    SeparateCostInputs,
    calculate_separate_cost,
)
from app.main import app
from app.services.route_demo import shaft_demo
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL
from tests.test_calculate_api import DOCX_CONTRACT
from tests.test_tool_baskets import _auth, _login


def test_registry_drill_pricing_and_norm_selection(client: TestClient) -> None:
    migration = import_module("migrations.versions.f31c8e194a26_tool_registry")

    async def seed_catalog() -> None:
        session_context = asynccontextmanager(app.dependency_overrides[get_session])
        async with session_context() as session:
            session.add_all(
                ToolRegistryItem(id=item_id, data=data)
                for item_id, data in migration.ROWS
            )
            await session.commit()

    assert client.portal is not None
    client.portal.call(seed_catalog)
    admin = _auth(_login(client, ADMIN_EMAIL))
    manager = _auth(_login(client, MANAGER_EMAIL))
    path = "/api/v1/tool-registry"
    response = client.get(path, headers=manager)
    assert response.status_code == 200, response.text
    registry = {row["id"]: row for row in response.json()}
    assert len(registry) == 18
    assert {key for key, row in registry.items() if row["blocked_reason"]} == {3, 7, 8}

    norms = {
        "route_key": "a" * 64,
        "setups": {},
        "steps": {"example": {
            "minutes_per_part": "2", "operator_fraction": "1",
            "tool_basket_code": "TOOL_REGISTRY",
            "tool_items": [{"item_id": registry[3]["item_id"], "quantity": 1}],
        }},
    }
    norms_path = "/api/v1/shaft-cost-norms"
    assert client.post(norms_path, headers=admin, json=norms).status_code == 422
    norms["steps"]["example"]["tool_items"][0]["item_id"] = registry[1]["item_id"]
    assert client.post(norms_path, headers=admin, json=norms).status_code == 201

    def quote_tool_cost(depth: float) -> Decimal:
        hole = {**DOCX_CONTRACT["features"][0], "diameter": 8.5, "depth": depth}
        response = client.post(
            "/api/v1/calculate/25d-feature",
            headers=manager, json={**DOCX_CONTRACT, "features": [hole]},
        )
        assert response.status_code == 200, response.text
        return Decimal(response.json()["tool_cost"])

    shallow, deep = quote_tool_cost(20), quote_tool_cost(50)
    drill = registry[12]
    budget = {key: drill[key] for key in (
        "price", "resource", "stock_qty", "regrind_count", "regrind_price_fraction",
    )}
    budget["price"] = str(Decimal(budget["price"]) + 22_500)
    url = f"{path}/12/budget"
    assert client.put(url, headers=manager, json=budget).status_code == 403
    saved = client.put(url, headers=admin, json=budget)
    assert saved.status_code == 200, saved.text
    assert saved.json()["price"] == budget["price"]
    assert quote_tool_cost(20) - shallow == Decimal("34.65")
    assert quote_tool_cost(50) == deep


def test_registry_units_in_separate_cost_and_replay() -> None:
    migration = import_module("migrations.versions.f31c8e194a26_tool_registry")
    registry = {
        UUID(int=item_id): ToolRegistryItemDTO.model_validate(
            {**data, "id": item_id, "item_id": UUID(int=item_id)}
        )
        for item_id, data in migration.ROWS
    }
    demo = shaft_demo()
    assert demo.result.report and demo.result.report.stepped_shaft
    baseline = demo.result.report.separate_cost
    assert baseline and baseline.norms
    step_id = next(
        step_id
        for step_id, norm in baseline.norms.steps.items()
        if norm.tool_basket_code
    )
    norm = StepTimeNormDTO(
        minutes_per_part=Decimal(1), operator_fraction=Decimal(1),
        tool_basket_code=TOOL_REGISTRY_CODE,
        tool_items=[
            ToolItemUseDTO(item_id=UUID(int=item_id), quantity=quantity)
            for item_id, quantity in ((1, 1), (4, 1), (14, 3), (16, 3))
        ],
    )
    inputs = SeparateCostInputs(
        geometry=net_metrics(demo.request),
        shaft=demo.result.report.stepped_shaft,
        route_key=baseline.route_key,
        policy=baseline.policy,
        norms=baseline.norms.model_copy(update={
            "steps": {**baseline.norms.steps, step_id: norm},
        }),
        profiles=baseline.profiles,
        baskets={}, basket_items={}, auxiliary=(), cooperation=(),
        center_groups={}, center_ids={}, registry_items=registry,
    )
    adapter = TypeAdapter(SeparateCostInputs)
    replay = adapter.validate_python(adapter.dump_python(inputs, mode="json"))
    result, _ = calculate_separate_cost(demo.request, replay)
    lines = [line for line in result.lines if line.tool_item]
    assert [line.basis_unit for line in lines] == ["мин", "смен", "отв.", "пров."]
    assert [line.basis for line in lines] == [20, Decimal("0.25"), 60, 60]
    assert [line.amount.batch for line in lines] == [
        Decimal("229.69"), Decimal("1.54"), Decimal("270.00"), Decimal("27.27"),
    ]

    trajectory = TrajectoryTimingDTO(segments=[
        TrajectorySegmentDTO(kind="cutting", length_mm=200, feed_mm_min=100),
        TrajectorySegmentDTO(kind="rapid", length_mm=1500, feed_mm_min=500),
    ])
    with_trajectory = norm.model_copy(update={
        "minutes_per_part": Decimal(5),
        "time_source": TimeSourceDTO(kind="trajectory", reference="CAM fixture"),
        "trajectory": trajectory,
    })
    assert inputs.norms is not None
    inputs = replace(inputs, norms=inputs.norms.model_copy(update={
        "steps": {**inputs.norms.steps, step_id: with_trajectory},
    }))
    legacy = adapter.dump_python(inputs, mode="json")
    legacy.pop("registry_uses_cutting_time")
    result, _ = calculate_separate_cost(demo.request, adapter.validate_python(legacy))
    assert [line.basis for line in result.lines if line.tool_item] == [
        100, Decimal("1.25"), 60, 60,
    ]
    current = replace(inputs, registry_uses_cutting_time=True)
    replay = adapter.validate_python(adapter.dump_python(current, mode="json"))
    result, _ = calculate_separate_cost(demo.request, replay)
    assert [line.basis for line in result.lines if line.tool_item] == [
        40, Decimal("0.5"), 60, 60,
    ]


def test_resource_checks_material_fit_and_available_linked_components() -> None:
    migration = import_module("migrations.versions.f31c8e194a26_tool_registry")
    registry = {
        item_id: ToolRegistryItemDTO.model_validate(
            {**data, "id": item_id, "item_id": UUID(int=item_id)}
        )
        for item_id, data in migration.ROWS
        if item_id in {1, 4}
    }
    center = CenterCapability(
        "CK6150V", "CK6150V",
        ProcessCapability.model_validate({
            "process": "turning",
            "workholding": "Патрон",
            "max_part_diameter_mm": 160,
            "max_part_length_mm": 120,
            "tools": [{
                "name": "PCLNR + CNMG",
                "iso_groups": ["P"],
                "registry_item_ids": [1, 4],
            }],
        }),
        registry=registry,
    )
    operation = OperationRequirements("turning", 45, 80)
    (candidate,) = assess_operation(operation, [center], "P").candidates
    assert candidate.selected_tool == "PCLNR + CNMG"
    assert candidate.tool_registry_item_ids == [1, 4]
    assert assess_operation(operation, [center], "N").status == "incompatible"
    oversized = replace(operation, part_diameter_mm=200)
    assert assess_operation(oversized, [center], "P").status == "incompatible"
    registry[1] = registry[1].model_copy(update={"stock_qty": 0})
    assert assess_operation(operation, [center], "P").status == "needs_data"


def test_selected_drill_drives_feed_and_tool_consumption() -> None:
    migration = import_module("migrations.versions.f31c8e194a26_tool_registry")
    drill_data = dict(migration.ROWS)[13]
    entry = ToolRegistryItemDTO.model_validate({
        **drill_data, "id": 13, "item_id": UUID(int=13),
    })
    rates = MasterDataRates(
        main=OperationRates("DRILL_CNC", "Сверление", 1, 1, 0, Decimal(18)),
        drilling_bands=(DrillingBand(4, 6, 200, 80),),
    )
    minutes, cost, terms, missing, _ = _route_drilling(
        (RouteDrilling(5, 10, 4),), rates, 1.0, Decimal(1), ((entry,),)
    )
    assert minutes == 0.6
    assert terms[0].effective_rate == 80
    assert cost > 0
    assert missing == []


def test_integral_shaft_costs_saw_and_turning_in_separate_operations() -> None:
    demo = shaft_demo()
    request = demo.request.model_copy(update={"calculation_mode": "integral"})
    stock = RoundStock(45, 80)
    gross = stock.volume_mm3(stock.purchase_length_mm)
    geometry = replace(net_metrics(request), round_stock=stock, v_gross_mm3=gross)
    migration = import_module("migrations.versions.f31c8e194a26_tool_registry")
    registry = tuple(
        ToolRegistryItemDTO.model_validate({
            **data, "id": item_id, "item_id": UUID(int=item_id),
        })
        for item_id, data in migration.ROWS if item_id in {1, 4}
    )
    rates = MasterDataRates(
        main=OperationRates("TURN_CNC_EXT", "Точение", 48, 3.8, 40, Decimal(30)),
        zones=(ZoneRate(
            "SAW_CUT", "Отрезка", 16, 0.4, 12, Decimal("12.50"),
            basket=ToolBasketRate("SAW_CUT", Decimal(3471), 1610),
        ),),
        tool_kits=(("TURN_CNC_EXT", registry),),
    )
    result = FeatureCostingEngine.calculate(request, rates, geometry)
    assert result.price_per_part and result.price_per_part > 0
    assert result.missing_normatives == []
    saw, turning, *_ = result.operations
    assert saw.code == "SAW_CUT"
    assert saw.setup_time_min == 12
    assert turning.time_lines and turning.charges
    expected_rough = gross - geometry.v_net_mm3 - stock.volume_mm3(stock.saw_kerf_mm)
    assert isclose(turning.time_lines[0].basis * 1000, expected_rough)
    assert any("CNMG 120408-PM" in (charge.source or "") for charge in turning.charges)


def test_vmc_passport_keeps_milling_and_drilling_in_one_setup() -> None:
    passport = import_module("migrations.versions.c4d8e2f6a7b1_vmc_route_passport")
    kits = import_module("migrations.versions.5da717ef4309_route_tool_kits")
    rows = dict(import_module("migrations.versions.f31c8e194a26_tool_registry").ROWS)
    registry = {
        item_id: ToolRegistryItemDTO.model_validate({
            **rows[item_id], "id": item_id, "item_id": UUID(int=item_id),
            **kits.MILL_GEOMETRY.get(item_id, {}),
        })
        for item_id in (9, 12)
    }
    centers = [
        CenterCapability(
            "EQ_JSJD_V_1160", "ОЦ", ProcessCapability.model_validate(capability),
            "MILLING_3AXIS", max_rpm=8000, rate_per_min=Decimal("35"),
            workspace_mm=passport.TRAVELS_MM, axes=3, registry=registry,
        )
        for capability in passport.CAPABILITIES
    ]
    plate = (157.0, 106.0, 26.0)

    def milling(
        *, stock_size_mm: tuple[float, float, float] = plate, **fields: float | None
    ) -> OperationRequirements:
        _, middle, largest = sorted(stock_size_mm)
        return OperationRequirements(
            "milling", hypot(middle, largest), largest,
            stock_size_mm=stock_size_mm, min_axes=3, **fields,
        )

    steps = {
        "base face": milling(reach_mm=3.02, min_tool_diameter_mm=50),
        "profile": milling(tool_diameter_mm=16, reach_mm=26.04),
        "shallow pocket": milling(
            tool_diameter_mm=10, reach_mm=15,
            max_holder_diameter_mm=12, max_corner_radius_mm=6,
        ),
        "through slot": milling(tool_diameter_mm=10, reach_mm=60.04),
        "narrow pocket": milling(
            reach_mm=1.26, max_tool_diameter_mm=2.5,
            max_holder_diameter_mm=2.5, max_corner_radius_mm=1.25,
        ),
        "small hole": OperationRequirements(
            "drilling", hypot(106, 157), 157,
            tool_diameter_mm=8.5, reach_mm=12, stock_size_mm=plate,
        ),
        "large hole": OperationRequirements(
            "drilling", hypot(106, 157), 157,
            tool_diameter_mm=30, reach_mm=20, stock_size_mm=plate,
        ),
    }
    assessments = {
        name: assess_operation(step, centers, "P") for name, step in steps.items()
    }
    assert {
        name: assessment.reason
        for name, assessment in assessments.items()
        if assessment.status != "compatible"
    } == {}
    check_shared_setup(list(assessments.values()))
    basket = " · списание по корзине операции"
    assert {
        name: assessment.candidates[0].selected_tool
        for name, assessment in assessments.items()
    } == {
        "base face": "Торцевая фреза Ø50–63, BT40" + basket,
        "profile": "Концевая фреза Ø16, BT40" + basket,
        "shallow pocket": "VHM-4F-D10-L75, цанга BT40",
        "through slot": "Концевая фреза Ø10 удлинённая, BT40" + basket,
        "narrow pocket": "Концевая фреза Ø2, BT40" + basket,
        "small hole": "VHM-DR-D8.5-5xD, цанга BT40",
        "large hole": "Сверла Ø3–40, патрон и оправки BT40" + basket,
    }
    assert all(
        assessment.candidates[0].machine_rate_per_min == Decimal("35")
        for assessment in assessments.values()
    )

    stainless = assess_operation(steps["profile"], centers, "N")
    assert stainless.status == "incompatible"
    assert stainless.reason == "Инструмент не подходит для ISO N."
    wide = milling(
        tool_diameter_mm=16, stock_size_mm=(700.0, 700.0, 100.0),
    )
    assert assess_operation(wide, centers).reason == (
        "Заготовка выходит за пределы рабочей зоны станка."
    )
