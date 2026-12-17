from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.services import scad_compiler
from app.services.calculation_service import CalculationService
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD

DOCX_CONTRACT = {
    "project_id": "123e4567-e89b-12d3-a456-426614174000",
    "batch_size": 20,
    "material": {
        "iso_group": "P",
        "k_mach_rough": "1.00",
        "k_mach_finish": "1.00",
        "density_g_cm3": "7.85",
        "cost_per_kg": "120.50",
        "scrap_price_per_kg": "15.00",
    },
    "base_template": {
        "type": "T2_BUSHING",
        "dimensions": {
            "outer_steps": [
                {"diameter": 160.0, "length": 20.0},
                {"diameter": 100.0, "length": 60.0},
            ],
            "inner_steps": [
                {"diameter": 72.0, "length": 35.0},
                {"diameter": 60.0, "length": 45.0},
            ],
        },
    },
    "features": [
        {
            "type": "HOLE_ARRAY",
            "count": 6,
            "diameter": 11.0,
            "depth": 20.0,
            "is_through": True,
            "tolerance": "IT11",
            "thread": None,
        },
        {
            "type": "HOLE_ARRAY",
            "count": 4,
            "diameter": 6.0,
            "depth": 15.0,
            "is_through": False,
            "tolerance": "IT7",
            "thread": "M6",
        },
    ],
    "margin_percent": "35.00",
}


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def test_calculate_requires_auth(client: TestClient) -> None:
    response = client.post("/api/v1/calculate/25d-feature", json=DOCX_CONTRACT)
    assert response.status_code == 401


def test_calculate_rejects_unknown_template(client: TestClient) -> None:
    token = _login(client)
    payload = {**DOCX_CONTRACT, "base_template": {"type": "T9_UNKNOWN"}}
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422


def test_calculate_docx_contract(client: TestClient) -> None:
    token = _login(client)
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=DOCX_CONTRACT,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["v_net_cm3"] > 0
    assert body["v_removed_cm3"] > 0
    assert body["m_gross_kg"] > body["m_net_kg"] > 0
    # Этап 1: прокат ГОСТ + материальный баланс (T2: Ø160+4=164 → ряд 180, L=86)
    assert body["standard_stock_diameter_mm"] == 180.0
    assert body["blank_length_mm"] == 86.0
    assert body["blank_weight_kg"] == pytest.approx(body["m_gross_kg"], abs=0.01)
    assert body["net_weight_kg"] == pytest.approx(body["m_net_kg"], abs=0.01)
    assert body["chip_weight_kg"] + body["mass_balance"][
        "saw_kerf_kg"
    ] == pytest.approx(body["blank_weight_kg"] - body["net_weight_kg"], abs=0.01)
    assert body["kim"] == pytest.approx(
        round(body["net_weight_kg"] / body["blank_weight_kg"], 3), abs=0.001
    )
    assert 0.0 < body["kim"] < 1.0
    assert body["machine_time_min"] > 0
    assert body["setup_time_min"] == 85.0
    assert {op["code"] for op in body["operations"]} == {
        "TURN_CNC_EXT",
        "TURN_CNC_INT",
        "FITTING",
        "QC",
    }
    assert float(body["price_per_part"]) > 0
    assert float(body["batch_total_price"]) == pytest.approx(
        float(body["price_per_part"]) * 20, abs=1.0
    )


@pytest.mark.parametrize(
    ("template", "features", "message"),
    [
        (
            {
                "type": "T3_FLANGE",
                "dimensions": {
                    "outer_diameter": 30,
                    "center_hole_diameter": 40,
                    "thickness": 10,
                },
            },
            [],
            "Диаметр центрального отверстия",
        ),
        (
            {
                "type": "T4_PLATE",
                "dimensions": {"length": 10, "width": 10, "height": 10},
            },
            [
                {
                    "type": "RECT_POCKET",
                    "count": 1,
                    "length": 20,
                    "width": 20,
                    "depth": 20,
                }
            ],
            "габариты детали",
        ),
    ],
)
def test_impossible_geometry_is_rejected_by_all_pricing_entry_points(
    client: TestClient, template: dict, features: list, message: str
) -> None:
    headers = {"Authorization": f"Bearer {_login(client)}"}
    request = {**DOCX_CONTRACT, "base_template": template, "features": features}
    base = "/api/v1/calculate/25d-feature"
    for path, body in (
        (base, request),
        (f"{base}/ladder", request),
        (
            f"{base}/sandbox",
            {"request": request, "override": {"kind": "KIT", "value": "1"}},
        ),
        (
            "/api/v1/quotes",
            {"request": request, "name": "Контроль геометрии", "status": "draft"},
        ),
    ):
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 422, response.text
        assert message in response.json()["detail"]


def test_scad_plate_keeps_model_method_when_hole_is_declared(
    client: TestClient,
) -> None:
    if not scad_compiler.is_available():
        pytest.skip("OpenSCAD недоступен")
    headers = {"Authorization": f"Bearer {_login(client)}"}
    request = {
        **DOCX_CONTRACT,
        "base_template": {
            "type": "T4_PLATE",
            "dimensions": {"length": 50, "width": 50, "height": 10},
        },
        "scad_code": "cube([50,50,10]);",
        "features": [],
    }
    base = "/api/v1/calculate/25d-feature"
    plain = client.post(base, json=request, headers=headers)
    with_hole = {
        **request,
        "features": [{"type": "HOLE_ARRAY", "count": 1, "diameter": 8, "depth": 10}],
    }
    calculation = client.post(base, json=with_hole, headers=headers)
    ladder = client.post(f"{base}/ladder", json=with_hole, headers=headers)
    assert plain.status_code == calculation.status_code == ladder.status_code == 200
    result = calculation.json()
    selection = result["calculation_selection"]
    assert (
        selection["geometry_method"]
        == plain.json()["calculation_selection"]["geometry_method"]
        == "model"
    )
    # Отверстия Ø8 в кубе нет: элемент вне модели исключается с пометкой
    # и не блокирует цену подтверждением.
    assert selection["review_reasons"] == []
    assert result["template_elements"][0]["status"] == "outside_model"
    assert result["price_per_part"] == plain.json()["price_per_part"]
    row = next(
        item for item in ladder.json() if item["batch_size"] == request["batch_size"]
    )
    assert row["calculation_selection"] == selection
    assert row["batch_total_price"] == result["batch_total_price"]


def test_missing_basket_only_allows_draft(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def missing_basket(*args: object) -> None:
        return None

    monkeypatch.setattr(CalculationService, "_basket_for", missing_basket)
    headers = {"Authorization": f"Bearer {_login(client)}"}
    calculated = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert calculated.status_code == 200
    result = calculated.json()
    assert result["price_per_part"] is None
    assert result["operations"]
    assert any("TURN_CNC_EXT" in reason for reason in result["missing_normatives"])
    payload = {
        "name": "Не заполнена корзина",
        "request": DOCX_CONTRACT,
        "expected_calculation_version": result["calculation_version"],
    }
    final = client.post(
        "/api/v1/quotes", json={**payload, "status": "final"}, headers=headers
    )
    draft = client.post(
        "/api/v1/quotes", json={**payload, "status": "draft"}, headers=headers
    )
    assert final.status_code == 422
    assert draft.status_code == 201
    assert (
        draft.json()["result"]["calculation_selection"]
        == result["calculation_selection"]
    )


def test_calculate_t5_housing(client: TestClient) -> None:
    token = _login(client)
    payload = {
        **DOCX_CONTRACT,
        "base_template": {
            "type": "T5_HOUSING",
            "dimensions": {
                "length": 200.0,
                "width": 100.0,
                "height": 60.0,
                "removal_ratio": 0.6,
            },
        },
        "batch_size": 10,
        "features": [
            {
                "type": "HOLE_ARRAY",
                "count": 4,
                "diameter": 11.0,
                "depth": 20.0,
                "tolerance": "IT11",
                "counterbore_diameter": 18.0,
                "counterbore_depth": 5.0,
            }
        ],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["v_net_cm3"] > 0
    assert body["m_gross_kg"] > body["m_net_kg"] > 0
    assert body["setup_time_min"] == 45.0


def test_calculate_tolerance_penalty_applied(client: TestClient) -> None:
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    strict = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    relaxed = client.post(
        "/api/v1/calculate/25d-feature",
        json={
            **DOCX_CONTRACT,
            "margin_percent": "35.00",
            "features": [
                {
                    "type": "HOLE_ARRAY",
                    "count": 6,
                    "diameter": 11.0,
                    "depth": 20.0,
                    "is_through": True,
                    "tolerance": "IT11",
                    "thread": None,
                }
            ],
        },
        headers=headers,
    )
    assert strict.status_code == 200
    assert relaxed.status_code == 200
    strict_time = strict.json()["machine_time_min"]
    relaxed_time = relaxed.json()["machine_time_min"]
    assert strict_time > relaxed_time


def test_calculate_with_cooperation(client: TestClient) -> None:
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    services = client.get("/api/v1/cooperation-services", headers=headers).json()
    heat = next(s for s in services if s["service_type"] == "HEAT_TREATMENT")
    galv = next(s for s in services if s["service_type"] == "GALVANIZING")

    # KG — авто-количество по массе; DM2 — ручное количество.
    payload = {
        **DOCX_CONTRACT,
        "cooperation": [
            {"service_id": heat["id"]},
            {"service_id": galv["id"], "qty_override": "5.000"},
        ],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature", json=payload, headers=headers
    )
    assert response.status_code == 200
    body = response.json()
    m_net = body["m_net_kg"]
    expected_heat = round(m_net * 85.00, 2)
    expected_total = round(expected_heat + 5 * 40.00, 2)
    assert float(body["cooperation_cost"]) == pytest.approx(expected_total, abs=0.5)
    units = {line["unit"]: line for line in body["cooperations"]}
    assert units["KG"]["unit_price"] == "85.00"
    assert units["DM2"]["qty"] == "5.000"
    assert units["DM2"]["cost"] == "200.00"

    # Без кооперации цена строго ниже (Ccoop входит до наценки).
    plain = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert plain.status_code == 200
    assert float(body["price_per_part"]) > float(plain.json()["price_per_part"])


def test_calculate_cooperation_moq_amortized(client: TestClient) -> None:
    """MOQ 20 кг при партии 1 шт → 20 кг/деталь, а не масса детали."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    services = client.get("/api/v1/cooperation-services", headers=headers).json()
    heat = next(s for s in services if s["service_type"] == "HEAT_TREATMENT")

    payload = {
        **DOCX_CONTRACT,
        "batch_size": 1,
        "cooperation": [{"service_id": heat["id"]}],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature", json=payload, headers=headers
    )
    assert response.status_code == 200
    body = response.json()
    line = body["cooperations"][0]
    assert float(line["qty"]) == pytest.approx(20.0)
    assert line["cost"] == "1700.00"


def test_calculate_cooperation_unknown_service(client: TestClient) -> None:
    token = _login(client)
    payload = {
        **DOCX_CONTRACT,
        "cooperation": [{"service_id": 9999}],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422
    assert "9999" in response.json()["detail"]


def test_batch_ladder(client: TestClient) -> None:
    token = _login(client)
    response = client.post(
        "/api/v1/calculate/25d-feature/ladder",
        json=DOCX_CONTRACT,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    rungs = response.json()
    sizes = [rung["batch_size"] for rung in rungs]
    # 1/5/10/25/50/100 + текущая партия 20 из DOCX_CONTRACT
    assert sizes == [1, 5, 10, 20, 25, 50, 100]
    prices = [float(rung["price_per_part"]) for rung in rungs]
    # Амортизация Tпз: цена за деталь убывает с тиражом
    assert prices == sorted(prices, reverse=True)
    assert prices[0] > prices[-1]
    for rung in rungs:
        assert float(rung["batch_total_price"]) == pytest.approx(
            float(rung["price_per_part"]) * rung["batch_size"], abs=1.0
        )


def test_batch_ladder_requires_auth(client: TestClient) -> None:
    response = client.post("/api/v1/calculate/25d-feature/ladder", json=DOCX_CONTRACT)
    assert response.status_code == 401


def test_dynamic_margin_by_capacity(client: TestClient) -> None:
    """TURNING_CNC загружена на 30% (seed) → Kmargin 0.55 для токарных T2;
    фрезерная группа без строки APS → Kmargin 1.0."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}

    turned = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert turned.status_code == 200
    body = turned.json()
    assert body["margin_multiplier"] == 0.55
    assert body["capacity_utilization_percent"] == 30.0
    turning = next(
        group
        for group in body["report"]["capacity_load"]["groups"]
        if group["work_center_group"] == "TURNING_CNC"
    )
    expected_minutes = sum(
        Decimal(op["charged_minutes_per_part"]) * DOCX_CONTRACT["batch_size"]
        + Decimal(str(op["setup_time_min"]))
        for op in body["operations"]
        if op["code"] == "TURN_CNC_EXT"
    )
    assert Decimal(turning["added_minutes"]) == expected_minutes > 0
    assert Decimal(turning["after_percent"]) > Decimal(turning["before_percent"])

    milled = client.post(
        "/api/v1/calculate/25d-feature",
        json={
            **DOCX_CONTRACT,
            "base_template": {
                "type": "T4_PLATE",
                "dimensions": {"length": 200.0, "width": 100.0, "height": 40.0},
            },
        },
        headers=headers,
    )
    assert milled.status_code == 200
    assert milled.json()["margin_multiplier"] == 1.0
    assert milled.json()["capacity_utilization_percent"] is None


def test_bottleneck_is_max_across_route_groups(client: TestClient) -> None:
    """Узкое место маршрута = max(Ugroup) по ВСЕМ группам маршрута
    (T2: главная TURNING_CNC + расточка TURNING_INT), а не только
    по группе главного станка."""
    admin_token = client.post(
        "/api/v1/auth/login",
        json={"email": ADMIN_EMAIL, "password": PASSWORD},
    ).json()["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    headers = {"Authorization": f"Bearer {_login(client)}"}

    # Расточная ячейка загружена ниже главной (20% < 30%) — узкое место
    # остаётся TURNING_CNC.
    created = client.post(
        "/api/v1/capacity",
        json={
            "work_center_group": "TURNING_INT",
            "total_fund_minutes": "100000.00",
            "scheduled_minutes": "20000.00",
        },
        headers=admin_headers,
    )
    assert created.status_code == 201

    calm = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert calm.status_code == 200
    body = calm.json()
    assert body["bottleneck_group"] == "TURNING_CNC"
    assert body["capacity_utilization_percent"] == 30.0
    assert body["margin_multiplier"] == 0.55

    # Перегруз расточной ячейки (96% > 95%) — она становится узким местом
    # маршрута: Surge Kmargin 2.0, хотя главный станок загружен на 30%.
    patched = client.patch(
        f"/api/v1/capacity/{created.json()['id']}",
        json={"scheduled_minutes": "96000.00"},
        headers=admin_headers,
    )
    assert patched.status_code == 200

    hot = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert hot.status_code == 200
    body = hot.json()
    assert body["bottleneck_group"] == "TURNING_INT"
    assert body["capacity_utilization_percent"] == 96.0
    assert body["margin_multiplier"] == 2.0
    assert float(body["price_per_part"]) > float(calm.json()["price_per_part"])


def test_stage2_setup_fields_phase_split_and_ra(client: TestClient) -> None:
    """Этап 2: установы/ПЗВ в ответе, разделение фаз Т2, коэффициент Ra."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    response = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert response.status_code == 200
    body = response.json()
    assert body["setup_count"] == 1
    assert body["machine_time_per_unit_min"] == body["machine_time_min"]
    assert body["setup_time_total_min"] == 85.0
    assert float(body["setup_cost_share_per_unit"]) == pytest.approx(
        (40.0 * 30.0 + 45.0 * 30.0) / 20.0, abs=0.01
    )
    turned_names = [
        op["name"] for op in body["operations"] if op["code"] == "TURN_CNC_EXT"
    ]
    assert any("черновая" in name for name in turned_names)
    assert any("чистовая" in name for name in turned_names)

    # Ra <= 1.6 — коэффициент чистового прохода 1.3 (сид ROUGHNESS/DEFAULT)
    fine = client.post(
        "/api/v1/calculate/25d-feature",
        json={**DOCX_CONTRACT, "surface_roughness_ra": 1.6},
        headers=headers,
    )
    assert fine.status_code == 200
    assert fine.json()["machine_time_min"] > body["machine_time_min"]


def test_stage3_aps_cycle_zone_and_rates_snapshot(client: TestClient) -> None:
    """Этап 3: производственный цикл, светофор мощности и слепок ставок."""
    from app.domain.engine.aps import capacity_zone, get_dynamic_margin_multiplier

    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    response = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert response.status_code == 200
    body = response.json()
    # Светофор согласован с загрузкой узкого места маршрута (предыдущие
    # тесты могли поднять TURNING_INT до 96% — проверяем консистентность)
    util = body["capacity_utilization_percent"]
    assert util is not None
    expected_zone = "GREEN" if util < 70.0 else ("YELLOW" if util <= 95.0 else "RED")
    assert body["capacity_zone"] == expected_zone
    assert body["capacity_zone_title"] is not None
    # T2: 2 станка маршрута → 1 переход → 4 ч пролеживания; кооперации нет
    assert body["inter_operation_hours"] == pytest.approx(4.0)
    assert body["cooperation_lead_days"] == 0.0
    assert body["production_cycle_working_days"] >= 1.0
    snapshot = body["rates_snapshot"]
    assert snapshot is not None
    assert "TURN_CNC_EXT" in snapshot["machine_rates_per_min"]
    assert "TURN_CNC_INT" in snapshot["machine_rates_per_min"]
    assert snapshot["material"]["cost_per_kg"] == "120.50"
    assert snapshot["coefficients"]["margin_multiplier"] == (
        get_dynamic_margin_multiplier(util)
    )
    assert capacity_zone(util) == (body["capacity_zone"], body["capacity_zone_title"])

    # Кооперация добавляет логистическое плечо +3 дня на услугу
    services = client.get("/api/v1/cooperation-services", headers=headers).json()
    heat = next(s for s in services if s["service_type"] == "HEAT_TREATMENT")
    with_coop = client.post(
        "/api/v1/calculate/25d-feature",
        json={**DOCX_CONTRACT, "cooperation": [{"service_id": heat["id"]}]},
        headers=headers,
    )
    assert with_coop.status_code == 200
    assert with_coop.json()["cooperation_lead_days"] == 3.0
    assert with_coop.json()["production_cycle_working_days"] > (
        body["production_cycle_working_days"]
    )


def test_floor_price_in_response(client: TestClient) -> None:
    """Пол цены (переменные издержки, антидемпинг): есть в ответе, ниже
    цены при марже 35%, растёт с кооперацией (Ccoop входит в пол)."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}

    plain = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    assert plain.status_code == 200
    body = plain.json()
    floor = body["floor_price_per_part"]
    assert floor is not None
    assert float(floor) > 0
    assert float(floor) < float(body["price_per_part"])

    services = client.get("/api/v1/cooperation-services", headers=headers).json()
    heat = next(s for s in services if s["service_type"] == "HEAT_TREATMENT")
    with_coop = client.post(
        "/api/v1/calculate/25d-feature",
        json={**DOCX_CONTRACT, "cooperation": [{"service_id": heat["id"]}]},
        headers=headers,
    )
    assert with_coop.status_code == 200
    assert float(with_coop.json()["floor_price_per_part"]) > float(floor)
