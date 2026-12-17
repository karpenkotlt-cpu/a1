"""P2 «Что-если» (План улучшений 1.2): снапшот базового варианта в КП.

Контракт: поле опционально (старые клиенты/КП не затронуты), снапшот
сохраняется как есть без серверного пересчёта, дельты считает фронт.
"""

import copy

from fastapi.testclient import TestClient

from tests.conftest import MANAGER_EMAIL, PASSWORD

BASE_REQUEST = {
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


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _auth(client: TestClient) -> dict[str, str]:
    return {"Authorization": f"Bearer {_login(client)}"}


def _calculate(client: TestClient, headers: dict[str, str], batch: int) -> dict:
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json={**BASE_REQUEST, "batch_size": batch},
        headers=headers,
    )
    assert response.status_code == 200
    return response.json()


def test_quote_without_baseline_stays_compatible(client: TestClient) -> None:
    headers = _auth(client)
    response = client.post(
        "/api/v1/quotes",
        json={"name": "КП без базового", "material_id": None, "request": BASE_REQUEST},
        headers=headers,
    )
    assert response.status_code == 201
    body = response.json()
    assert body["baseline"] is None

    detail = client.get(f"/api/v1/quotes/{body['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["baseline"] is None


def test_quote_with_baseline_roundtrip(client: TestClient) -> None:
    headers = _auth(client)
    # Сценарий «что-если»: базовый расчёт при партии 20 зафиксирован,
    # текущий — партия 50; дельты между ними считает фронт
    base_result = _calculate(client, headers, batch=20)
    current_request = {**BASE_REQUEST, "batch_size": 50}
    baseline = {
        "name": "База: партия 20",
        "request": copy.deepcopy(BASE_REQUEST),
        "result": base_result,
        "created_at": "2026-11-05T12:00:00",
    }

    response = client.post(
        "/api/v1/quotes",
        json={
            "name": "КП с базовым",
            "material_id": None,
            "request": current_request,
            "baseline": baseline,
        },
        headers=headers,
    )
    assert response.status_code == 201
    body = response.json()

    # Снапшот сохраняется как есть (без пересчёта) и возвращается целиком
    assert body["baseline"]["name"] == "База: партия 20"
    assert body["baseline"]["request"]["batch_size"] == 20
    assert body["baseline"]["result"]["price_per_part"] == base_result["price_per_part"]
    assert float(body["result"]["batch_total_price"]) > 0

    detail = client.get(f"/api/v1/quotes/{body['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["baseline"]["name"] == "База: партия 20"
    assert (
        detail.json()["baseline"]["result"]["machine_time_min"]
        == base_result["machine_time_min"]
    )


def test_baseline_snapshot_is_not_recalculated(client: TestClient) -> None:
    """Числа базового снапшота побитово совпадают с отправленными —
    сервер не пересчитывает «базовый» вариант повторно."""
    headers = _auth(client)
    base_result = _calculate(client, headers, batch=20)
    response = client.post(
        "/api/v1/quotes",
        json={
            "name": "Побитовый снапшот",
            "material_id": None,
            "request": {**BASE_REQUEST, "batch_size": 50},
            "baseline": {
                "name": "База",
                "request": copy.deepcopy(BASE_REQUEST),
                "result": base_result,
                "created_at": "2026-11-05T12:00:00",
            },
        },
        headers=headers,
    )
    assert response.status_code == 201
    assert response.json()["baseline"]["result"] == base_result


def test_invalid_baseline_rejected(client: TestClient) -> None:
    headers = _auth(client)
    response = client.post(
        "/api/v1/quotes",
        json={
            "name": "Сломанный базовый",
            "material_id": None,
            "request": BASE_REQUEST,
            "baseline": {
                "name": "База",
                "request": {"batch_size": "не число"},
                "result": {},
                "created_at": "2026-11-05T12:00:00",
            },
        },
        headers=headers,
    )
    assert response.status_code == 422
