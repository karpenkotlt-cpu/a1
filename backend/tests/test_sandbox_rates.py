"""P4 «Песочница норматива» (План улучшений 3.2): подмена одного
норматива НСИ при расчёте эталонной детали — без записи в справочник.

Проверки: цена/время реагируют в правильную сторону, исходный расчёт
не меняется (кеш/БД не затронуты), ошибки валидации — 422.
"""

from fastapi.testclient import TestClient

from tests.conftest import MANAGER_EMAIL, PASSWORD

SANDBOX_REQUEST = {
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
        }
    ],
    "margin_percent": "35.00",
}


def _login(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _sandbox(
    client: TestClient,
    headers: dict[str, str],
    kind: str,
    value: str,
    **extra: object,
) -> object:
    response = client.post(
        "/api/v1/calculate/25d-feature/sandbox",
        json={
            "request": SANDBOX_REQUEST,
            "override": {"kind": kind, "value": value, **extra},
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_sandbox_q_rough_speeds_up(client: TestClient) -> None:
    headers = _login(client)
    base = client.post(
        "/api/v1/calculate/25d-feature", json=SANDBOX_REQUEST, headers=headers
    ).json()
    boosted = _sandbox(
        client, headers, "Q_ROUGH", "96.000", operation_code="TURN_CNC_EXT"
    )
    # Q ×2 → t_rough ×0.5: машинное время падает, цена падает
    assert boosted["machine_time_min"] < base["machine_time_min"]
    assert float(boosted["price_per_part"]) < float(base["price_per_part"])
    # Сам эталонный расчёт не изменился (кеш НСИ не затронут override-ом)
    after = client.post(
        "/api/v1/calculate/25d-feature", json=SANDBOX_REQUEST, headers=headers
    ).json()
    assert after["price_per_part"] == base["price_per_part"]


def test_sandbox_kit_raises_price(client: TestClient) -> None:
    headers = _login(client)
    base = client.post(
        "/api/v1/calculate/25d-feature", json=SANDBOX_REQUEST, headers=headers
    ).json()
    with_kit = _sandbox(client, headers, "KIT", "2.600")
    # KIT множит чистовое время → время и цена растут
    assert with_kit["machine_time_min"] > base["machine_time_min"]
    assert float(with_kit["price_per_part"]) > float(base["price_per_part"])


def test_sandbox_drill_feed_and_machine_rate(client: TestClient) -> None:
    headers = _login(client)
    base = client.post(
        "/api/v1/calculate/25d-feature", json=SANDBOX_REQUEST, headers=headers
    ).json()
    faster = _sandbox(client, headers, "DRILL_FEED", "900", drill_type="CARBIDE")
    assert faster["machine_time_min"] < base["machine_time_min"]

    pricey = _sandbox(
        client, headers, "MACHINE_RATE", "60.0000", operation_code="TURN_CNC_EXT"
    )
    assert pricey["machine_time_min"] == base["machine_time_min"]
    assert float(pricey["price_per_part"]) > float(base["price_per_part"])


def test_sandbox_operation_not_in_route_rejected(client: TestClient) -> None:
    headers = _login(client)
    response = client.post(
        "/api/v1/calculate/25d-feature/sandbox",
        json={
            "request": SANDBOX_REQUEST,
            "override": {
                "kind": "Q_ROUGH",
                "value": "50",
                "operation_code": "MILL_CNC_FACE",
            },
        },
        headers=headers,
    )
    assert response.status_code == 422
    assert "не входит в маршрут" in response.json()["detail"]


def test_sandbox_validation_requires_target(client: TestClient) -> None:
    headers = _login(client)
    response = client.post(
        "/api/v1/calculate/25d-feature/sandbox",
        json={
            "request": SANDBOX_REQUEST,
            "override": {"kind": "Q_ROUGH", "value": "50"},
        },
        headers=headers,
    )
    assert response.status_code == 422

    response = client.post(
        "/api/v1/calculate/25d-feature/sandbox",
        json={
            "request": SANDBOX_REQUEST,
            "override": {"kind": "DRILL_FEED", "value": "300"},
        },
        headers=headers,
    )
    assert response.status_code == 422
