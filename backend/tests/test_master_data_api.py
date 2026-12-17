from fastapi.testclient import TestClient

from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD


def _login(client: TestClient, email: str) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_operations_require_auth(client: TestClient) -> None:
    assert client.get("/api/v1/operations").status_code == 401
    assert client.get("/api/v1/work-centers").status_code == 401
    assert client.get("/api/v1/coefficients").status_code == 401
    assert client.get("/api/v1/auxiliary-operations").status_code == 401
    assert client.get("/api/v1/drilling-rates").status_code == 401
    assert client.get("/api/v1/cooperation-services").status_code == 401


def test_list_and_update_operations(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    response = client.get("/api/v1/operations", headers=manager)
    assert response.status_code == 200
    operations = response.json()
    assert len(operations) == 3
    turning = next(op for op in operations if op["code"] == "TURN_CNC_EXT")
    assert turning["setup_time_base_min"] == "40.0"
    assert len(turning["rates"]) == 1
    rate = turning["rates"][0]
    assert rate["material_iso_group"] == "P"
    assert rate["q_rough_cm3_min"] == "48.000"
    assert rate["s_finish_dm2_min"] == "3.800"

    denied = client.patch(
        f"/api/v1/operations/{turning['id']}",
        json={"setup_time_base_min": "50.0"},
        headers=manager,
    )
    assert denied.status_code == 403

    updated = client.patch(
        f"/api/v1/operations/{turning['id']}",
        json={"setup_time_base_min": "50.0"},
        headers=admin,
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["setup_time_base_min"] == "50.0"
    assert len(body["rates"]) == 1

    missing = client.patch(
        "/api/v1/operations/9999",
        json={"setup_time_base_min": "50.0"},
        headers=admin,
    )
    assert missing.status_code == 404


def test_update_operation_rate(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    operations = client.get("/api/v1/operations", headers=manager).json()
    turning = next(op for op in operations if op["code"] == "TURN_CNC_EXT")
    rate_id = turning["rates"][0]["id"]

    denied = client.patch(
        f"/api/v1/operation-rates/{rate_id}",
        json={"q_rough_cm3_min": "50.000"},
        headers=manager,
    )
    assert denied.status_code == 403

    updated = client.patch(
        f"/api/v1/operation-rates/{rate_id}",
        json={"q_rough_cm3_min": "50.000", "s_finish_dm2_min": "4.000"},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["q_rough_cm3_min"] == "50.000"
    assert updated.json()["s_finish_dm2_min"] == "4.000"

    missing = client.patch(
        "/api/v1/operation-rates/9999",
        json={"q_rough_cm3_min": "50.000"},
        headers=admin,
    )
    assert missing.status_code == 404


def test_create_center_and_round_trip_route_passport(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))
    path = "/api/v1/work-centers"
    spec = {"code": "TEST_HOBBER", "name": "Hobber", "machine_type": "GEAR_CUTTING"}
    assert client.post(path, json=spec, headers=manager).status_code == 403
    created = client.post(path, json=spec, headers=admin)
    assert created.status_code == 201, created.text
    center_id = created.json()["id"]
    assert client.post(path, json=spec, headers=admin).status_code == 409
    capabilities = [
        {
            "process": "gear_cutting",
            "workholding": "Arbor",
            "max_part_diameter_mm": 280,
            "max_part_length_mm": 120,
            "min_helix_deg": -20,
            "max_helix_deg": 20,
            "tools": [
                {
                    "name": "Hob m2",
                    "gear_module_mm": 2,
                    "gear_pressure_angle_deg": 20,
                    "reach_mm": 50,
                }
            ],
        }
    ]
    updated = client.patch(
        f"{path}/{center_id}", json={"route_capabilities": capabilities}, headers=admin
    )
    assert updated.status_code == 200, updated.text
    saved = next(
        row
        for row in client.get(path, headers=manager).json()
        if row["id"] == center_id
    )
    assert saved["route_capabilities"][0]["tools"][0]["gear_module_mm"] == 2
    history = client.get("/api/v1/nsi-audit", headers=admin)
    assert history.status_code == 200, history.text
    assert any(
        row["entity_id"] == center_id and "route_capabilities" in row["changes"]
        for row in history.json()
    )


def test_list_and_update_work_centers(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    response = client.get("/api/v1/work-centers", headers=manager)
    assert response.status_code == 200
    centers = response.json()
    assert len(centers) == 3
    turn = next(c for c in centers if c["code"] == "TURN_CNC_01")
    assert turn["machine_rate_per_min"] == "30.0000"
    assert turn["machine_type"] == "TURNING_CNC"
    # Расточная ячейка TURNING_INT входит в перечень рабочих центров
    turning_int = next(c for c in centers if c["code"] == "TURN_INT_01")
    assert turning_int["machine_rate_per_min"] == "30.0000"

    denied = client.patch(
        f"/api/v1/work-centers/{turn['id']}",
        json={"machine_rate_per_min": "32.5000"},
        headers=manager,
    )
    assert denied.status_code == 403

    updated = client.patch(
        f"/api/v1/work-centers/{turn['id']}",
        json={"machine_rate_per_min": "32.5000"},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["machine_rate_per_min"] == "32.5000"

    missing = client.patch(
        "/api/v1/work-centers/9999",
        json={"machine_rate_per_min": "32.5000"},
        headers=admin,
    )
    assert missing.status_code == 404


def test_equipment_catalog_edits_and_archive(client: TestClient) -> None:
    admin = _auth(_login(client, ADMIN_EMAIL))
    manager = _auth(_login(client, MANAGER_EMAIL))
    path = "/api/v1/work-centers"
    fields = {
        "code": "DRILL_TEST",
        "name": "Тестовая супердрель",
        "machine_type": "EDM_DRILLING",
        "equipment_type": "Супердрель с ЧПУ",
        "specifications": "Ход X 200 мм",
        "data_reliability": "Частично",
        "workspace_x_mm": "200.0",
        "machine_rate_per_min": "45.0000",
    }
    created = client.post(path, headers=admin, json=fields)
    assert created.status_code == 201, created.text
    center_id = created.json()["id"]
    assert all(created.json()[key] == value for key, value in fields.items())
    center_path = f"{path}/{center_id}"

    changes = {
        "name": "DD703", "data_reliability": "Подтверждено", "workspace_x_mm": None
    }
    updated = client.patch(center_path, headers=admin, json=changes)
    assert updated.status_code == 200, updated.text
    rows = client.get(path, headers=manager).json()
    listed = next(row for row in rows if row["id"] == center_id)
    assert all(listed[key] == value for key, value in changes.items())
    assert listed["specifications"] == fields["specifications"]

    calendar_path = "/api/v1/resource-calendar"
    shift = {
        "work_center_id": center_id,
        "kind": "shift",
        "starts_at": "2026-11-25T08:00:00+04:00",
        "ends_at": "2026-11-25T12:00:00+04:00",
    }
    assert client.post(calendar_path, headers=admin, json=shift).status_code == 201
    assert client.delete(center_path, headers=manager).status_code == 403
    assert client.delete(center_path, headers=admin).status_code == 204
    assert client.patch(center_path, headers=admin, json=changes).status_code == 404
    assert client.post(path, headers=admin, json=fields).status_code == 409
    shown_ids = {row["id"] for row in client.get(path, headers=manager).json()}
    assert center_id not in shown_ids

    calendar = client.get(
        calendar_path, headers=manager,
        params={"work_center_id": center_id, "from_date": "2026-11-25"},
    )
    assert calendar.status_code == 200, calendar.text
    assert len(calendar.json()["entries"]) == 1
    assert client.post(calendar_path, headers=admin, json=shift).status_code == 404

    history = client.get("/api/v1/nsi-audit", headers=admin).json()
    assert any(
        row["entity_id"] == center_id and row["changes"].get("action") == "delete"
        for row in history
    )


def test_equipment_price_and_rate_are_independent(client: TestClient) -> None:
    admin = _auth(_login(client, ADMIN_EMAIL))
    created = client.post(
        "/api/v1/work-centers", headers=admin,
        json={
            "code": "MILL_PRICE_ONLY",
            "name": "Фрезерный центр",
            "machine_type": "MILLING_3AXIS",
            "machine_cost": "6500000.00",
        },
    )
    assert created.status_code == 201, created.text
    center = created.json()
    assert center["machine_cost"] == "6500000.00"
    assert center["machine_rate_per_min"] is None
    center_path = f"/api/v1/work-centers/{center['id']}"

    updated = client.patch(
        center_path, headers=admin,
        json={"machine_cost": "6400000.00", "machine_rate_per_min": "35.0000"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["machine_rate_per_min"] == "35.0000"
    cleared = client.patch(
        center_path, headers=admin, json={"machine_rate_per_min": None}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["machine_rate_per_min"] is None
    assert cleared.json()["machine_cost"] == "6400000.00"

    operation = client.post(
        "/api/v1/operations", headers=admin,
        json={
            "code": "KEYWAY_CUT",
            "work_center_group": "MILLING_3AXIS",
            "setup_time_base_min": "20.0",
            "q_rough_cm3_min": "1.000",
            "s_finish_dm2_min": "0.500",
            "tool_set_cost": "1500.00",
            "tool_life_min": "45.00",
        },
    )
    assert operation.status_code == 201, operation.text


def test_list_and_update_coefficients(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    response = client.get("/api/v1/coefficients", headers=manager)
    assert response.status_code == 200
    coefficients = response.json()
    # IT11 + IT7 + SETUP_5AXIS + ROUGHNESS (сид MODEL-режима и Этапа 2)
    # + GEAR_PRESSURE_ANGLE (угол профиля венца по умолчанию, стадия 1)
    assert len(coefficients) == 5
    it7 = next(c for c in coefficients if c["code"] == "IT7")
    assert it7["multiplier"] == "2.600"
    pressure = next(c for c in coefficients if c["coef_type"] == "GEAR_PRESSURE_ANGLE")
    assert pressure["multiplier"] == "20.000"

    # Угол профиля по умолчанию правится в НСИ администратором
    edited = client.patch(
        f"/api/v1/coefficients/{pressure['id']}",
        json={"multiplier": "14.500"},
        headers=admin,
    )
    assert edited.status_code == 200
    assert edited.json()["multiplier"] == "14.500"

    denied = client.patch(
        f"/api/v1/coefficients/{it7['id']}",
        json={"multiplier": "2.800"},
        headers=manager,
    )
    assert denied.status_code == 403

    updated = client.patch(
        f"/api/v1/coefficients/{it7['id']}",
        json={"multiplier": "2.800"},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["multiplier"] == "2.800"

    missing = client.patch(
        "/api/v1/coefficients/9999",
        json={"multiplier": "2.800"},
        headers=admin,
    )
    assert missing.status_code == 404


def test_list_and_update_auxiliary_operations(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    response = client.get("/api/v1/auxiliary-operations", headers=manager)
    assert response.status_code == 200
    operations = response.json()
    assert len(operations) == 2
    fitting = next(op for op in operations if op["code"] == "FITTING")
    assert fitting["fixed_time_min"] == "3.00"
    assert fitting["rate_per_min"] == "1.2000"

    denied = client.patch(
        f"/api/v1/auxiliary-operations/{fitting['id']}",
        json={"fixed_time_min": "4.00"},
        headers=manager,
    )
    assert denied.status_code == 403

    updated = client.patch(
        f"/api/v1/auxiliary-operations/{fitting['id']}",
        json={"fixed_time_min": "4.00", "is_active": False},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["fixed_time_min"] == "4.00"
    assert updated.json()["is_active"] is False

    missing = client.patch(
        "/api/v1/auxiliary-operations/9999",
        json={"fixed_time_min": "4.00"},
        headers=admin,
    )
    assert missing.status_code == 404


def test_list_and_update_drilling_rates(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    response = client.get("/api/v1/drilling-rates", headers=manager)
    assert response.status_code == 200
    rates = response.json()
    assert len(rates) == 5
    first = rates[0]
    assert first["diameter_from_mm"] == "3.0"
    assert first["diameter_to_mm"] == "5.5"
    assert first["carbide_feed_mm_min"] == "280.0"

    denied = client.patch(
        f"/api/v1/drilling-rates/{first['id']}",
        json={"carbide_feed_mm_min": "300.0"},
        headers=manager,
    )
    assert denied.status_code == 403

    updated = client.patch(
        f"/api/v1/drilling-rates/{first['id']}",
        json={"carbide_feed_mm_min": "300.0", "hss_feed_mm_min": "80.0"},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["carbide_feed_mm_min"] == "300.0"
    assert updated.json()["hss_feed_mm_min"] == "80.0"

    missing = client.patch(
        "/api/v1/drilling-rates/9999",
        json={"carbide_feed_mm_min": "300.0"},
        headers=admin,
    )
    assert missing.status_code == 404


def test_cooperation_services_crud(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    payload = {
        "service_type": "HEAT_TREATMENT",
        "unit": "KG",
        "price_per_unit": "85.00",
        "contractor": "Термо-Пром",
        "min_lot_qty": "20.00",
    }

    denied = client.post("/api/v1/cooperation-services", json=payload, headers=manager)
    assert denied.status_code == 403

    created = client.post("/api/v1/cooperation-services", json=payload, headers=admin)
    assert created.status_code == 201
    body = created.json()
    service_id = body["id"]
    assert body["service_type"] == "HEAT_TREATMENT"
    assert body["price_per_unit"] == "85.00"
    assert body["contractor"] == "Термо-Пром"

    listing = client.get("/api/v1/cooperation-services", headers=manager)
    assert listing.status_code == 200
    count_after_create = len(listing.json())
    assert count_after_create >= 3  # seed conftest (термо + гальваника) + новая

    updated = client.patch(
        f"/api/v1/cooperation-services/{service_id}",
        json={"price_per_unit": "92.50"},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["price_per_unit"] == "92.50"

    deleted = client.delete(f"/api/v1/cooperation-services/{service_id}", headers=admin)
    assert deleted.status_code == 204

    gone = client.get("/api/v1/cooperation-services", headers=manager)
    assert len(gone.json()) == count_after_create - 1

    missing = client.delete("/api/v1/cooperation-services/9999", headers=admin)
    assert missing.status_code == 404


def test_capacity_load_crud(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    listing = client.get("/api/v1/capacity", headers=manager)
    assert listing.status_code == 200
    rows = listing.json()
    turning = next(r for r in rows if r["work_center_group"] == "TURNING_CNC")
    assert turning["utilization_percent"] == 30.0

    denied = client.patch(
        f"/api/v1/capacity/{turning['id']}",
        json={"scheduled_minutes": "95000.00"},
        headers=manager,
    )
    assert denied.status_code == 403

    # 30% → 95%: utilization (generated) пересчитывается
    updated = client.patch(
        f"/api/v1/capacity/{turning['id']}",
        json={"scheduled_minutes": "95000.00"},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["utilization_percent"] == 95.0

    created = client.post(
        "/api/v1/capacity",
        json={
            "work_center_group": "MILLING_3AXIS",
            "total_fund_minutes": "100000.00",
            "scheduled_minutes": "20000.00",
        },
        headers=admin,
    )
    assert created.status_code == 201
    assert created.json()["utilization_percent"] == 20.0

    conflict = client.post(
        "/api/v1/capacity",
        json={
            "work_center_group": "MILLING_3AXIS",
            "total_fund_minutes": "100000.00",
        },
        headers=admin,
    )
    assert conflict.status_code == 409

    missing = client.patch(
        "/api/v1/capacity/9999",
        json={"scheduled_minutes": "1.00"},
        headers=admin,
    )
    assert missing.status_code == 404


def test_nsi_audit_trail(client: TestClient) -> None:
    """Audit trail НСИ («честность», Этап 4): мутация оставляет след
    «кто/когда/что»; журнал читается авторизованными."""
    assert client.get("/api/v1/nsi-audit").status_code == 401

    admin = _auth(_login(client, ADMIN_EMAIL))
    coefficients = client.get("/api/v1/coefficients", headers=admin).json()
    target = next(c for c in coefficients if c["coef_type"] == "TOLERANCE")
    patched = client.patch(
        f"/api/v1/coefficients/{target['id']}",
        json={"multiplier": "2.700"},
        headers=admin,
    )
    assert patched.status_code == 200

    log = client.get("/api/v1/nsi-audit", headers=admin).json()
    entry = next(
        (
            row
            for row in log
            if row["entity"] == "coefficient"
            and row["entity_id"] == target["id"]
            and "multiplier" in row["changes"]
        ),
        None,
    )
    assert entry is not None, f"мутация не оставила след: {log}"
    assert entry["user_email"] == ADMIN_EMAIL
    # NUMERIC → строка (как в DTO), без потери точности
    assert entry["changes"]["multiplier"] == "2.700"
