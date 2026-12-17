"""P0 («План улучшений 04.11», 2.2): защита от недооценки — сверление вне
диапазонов drilling_bands даёт явное предупреждение вместо молчаливого
нулевого времени; отсутствие корзины инструмента подсвечивается отдельно."""

from dataclasses import replace
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.domain.dto.calculation import CalculateRequestDTO
from app.domain.engine.costing import (
    DrillingBand,
    FeatureCostingEngine,
    MasterDataRates,
    ModelCostingInputs,
    OperationRates,
    RouteCostZone,
    RouteDrilling,
    ToolBasketRate,
    ZoneRate,
)
from app.domain.engine.feature_pipeline import FeatureCut, StockMetrics
from tests.conftest import MANAGER_EMAIL, PASSWORD

MATERIAL = {
    "iso_group": "P",
    "k_mach_rough": "1.00",
    "k_mach_finish": "1.00",
    "density_g_cm3": "7.85",
    "cost_per_kg": "120.50",
}

TEMPLATE = {
    "type": "T4_PLATE",
    "dimensions": {"length": 200.0, "width": 100.0, "height": 40.0},
}


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _rates() -> MasterDataRates:
    return MasterDataRates(
        main=OperationRates(
            code="MILL_CNC_FACE",
            name="Фрезерная ЧПУ",
            q_rough_cm3_min=38.0,
            s_finish_dm2_min=6.5,
            setup_time_min=45.0,
            machine_rate_per_min=Decimal("20.0000"),
        ),
        kit_multiplier=1.0,
        drilling_bands=(
            DrillingBand(
                diameter_from_mm=6.0,
                diameter_to_mm=10.5,
                carbide_feed_mm_min=380.0,
                hss_feed_mm_min=95.0,
            ),
        ),
        # drill_baskets пустой: отдельно проверяем предупреждение корзины
    )


def _model_request(**overrides: object) -> CalculateRequestDTO:
    payload: dict[str, object] = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 10,
        "material": MATERIAL,
        "scad_code": "cube([100, 100, 20]);",
    }
    payload.update(overrides)
    return CalculateRequestDTO.model_validate(payload)


def _inputs() -> ModelCostingInputs:
    base_v = 100.0 * 100.0 * 20.0
    base_a = 2.0 * (100 * 100 + 2 * 100 * 20)
    return ModelCostingInputs(
        v_base_mm3=base_v,
        a_base_mm2=base_a,
        v_final_mm3=base_v,
        a_final_mm2=base_a,
        stock=StockMetrics(
            v_gross_mm3=106.0 * 106.0 * 26.0,
            v_removed_base_mm3=106.0 * 106.0 * 26.0 - base_v,
        ),
        cuts={},
        a_inner_mm2=0.0,
        morphology="PRISMATIC_MILLING",
        setups=1,
        requires_5axis=False,
    )


def test_model_drill_out_of_bands_warns_not_silently_zero() -> None:
    """Ø3 вне диапазона 6–10.5: время не начислено, но предупреждение есть."""
    request = _model_request(
        features=[
            {
                "type": "CSG_FEATURE",
                "feature_id": "tiny",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=30, d=3)",
                "tool_diameter_mm": 3.0,
            }
        ]
    )
    inputs = replace(
        _inputs(), cuts={"tiny": FeatureCut(v_cut_mm3=400.0, a_cut_mm2=280.0)}
    )
    result = FeatureCostingEngine.calculate_model(request, _rates(), inputs)
    assert any("Ø3" in w and "вне диапазонов" in w for w in result.warnings)


def test_model_drill_in_bands_no_warning() -> None:
    request = _model_request(
        features=[
            {
                "type": "CSG_FEATURE",
                "feature_id": "ok",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=30, d=8)",
                "tool_diameter_mm": 8.0,
            }
        ]
    )
    inputs = replace(
        _inputs(), cuts={"ok": FeatureCut(v_cut_mm3=1000.0, a_cut_mm2=500.0)}
    )
    result = FeatureCostingEngine.calculate_model(request, _rates(), inputs)
    # Подача есть, корзины нет — только предупреждение корзины
    assert not any("вне диапазонов" in w for w in result.warnings)
    assert any("корзины" in w for w in result.warnings)


def test_model_prices_saw_section_and_charges_only_independent_drill_setup() -> None:
    saw = ZoneRate(
        code="SAW_CUT",
        name="Отрезка",
        q_rough_cm3_min=16.0,
        s_finish_dm2_min=0.4,
        setup_time_min=12.0,
        machine_rate_per_min=Decimal("12.50"),
        basket=ToolBasketRate(
            operation_group="SAW_CUT", tool_set_cost=Decimal(3471), tool_life_min=1610,
        ),
    )
    drill_zone = RouteCostZone(
        "DRILL_CNC", "Сверление", 1000, 750, 1, drills=(RouteDrilling(8, 20, 2),),
    )
    rates = replace(
        _rates(),
        zones=(
            saw,
            replace(saw, code="DRILL_CNC", setup_time_min=20.0),
            replace(saw, code="DRILL_CNC_PILOT", shares_setup=True),
        ),
    )
    inputs = replace(_inputs(), route_zones=(
        RouteCostZone("SAW_CUT", "Отрезка", 16000, 0, 1, saw_area_mm2=4000),
        drill_zone,
        replace(drill_zone, code="DRILL_CNC_PILOT", shares_setup=True),
    ))
    result = FeatureCostingEngine.calculate_model(_model_request(), rates, inputs)
    operations = {row.code: row for row in result.operations}
    saw_op = operations["SAW_CUT"]
    assert saw_op.time_lines and saw_op.time_lines[0].minutes == pytest.approx(1.0)
    assert saw_op.setup_time_min == 12
    assert saw_op.tool_cost and saw_op.tool_cost > 0
    pattern, pilot = (operations[code] for code in ("DRILL_CNC", "DRILL_CNC_PILOT"))
    assert pattern.machine_time_min == pilot.machine_time_min > 0
    assert pattern.setup_time_min == 20
    assert pilot.setup_time_min == 0


def test_api_template_out_of_bands_warns(client: TestClient) -> None:
    """TEMPLATE-режим: HOLE_ARRAY Ø2 вне bands — предупреждение в ответе."""
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "material": MATERIAL,
        "base_template": TEMPLATE,
        "features": [
            {"type": "HOLE_ARRAY", "count": 2, "diameter": 2.0, "depth": 10.0}
        ],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    warnings = response.json()["warnings"]
    assert any("Ø2" in w and "вне диапазонов" in w for w in warnings)


def test_api_no_warnings_for_normal_request(client: TestClient) -> None:
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "material": MATERIAL,
        "base_template": TEMPLATE,
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.json()["warnings"] == []
