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


def test_tool_baskets_require_auth(client: TestClient) -> None:
    response = client.get("/api/v1/tool-baskets")
    assert response.status_code == 401


def test_list_and_update_tool_baskets(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    response = client.get("/api/v1/tool-baskets", headers=manager)
    assert response.status_code == 200
    baskets = response.json()
    drill = next(
        b
        for b in baskets
        if b["operation_group"] == "DRILL_CARBIDE" and b["diameter_from_mm"] == "11.0"
    )
    assert drill["regrindable"] is True
    assert drill["diameter_from_mm"] == "11.0"

    denied = client.patch(
        f"/api/v1/tool-baskets/{drill['id']}",
        json={"tool_set_cost": "9999.00"},
        headers=manager,
    )
    assert denied.status_code == 403

    updated = client.patch(
        f"/api/v1/tool-baskets/{drill['id']}",
        json={"tool_set_cost": "9999.00", "tool_life_min": "60"},
        headers=admin,
    )
    assert updated.status_code == 200
    assert updated.json()["tool_set_cost"] == "9999.00"
    assert updated.json()["tool_life_min"] == "60.00"


def test_tool_item_catalog_permissions_and_validation(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))
    path = "/api/v1/tool-baskets"
    basket = next(
        row
        for row in client.get(path, headers=manager).json()
        if row["operation_group"] == "TURN_CNC_EXT"
    )
    url = f"{path}/{basket['id']}"
    position = {
        "id": "03fa3000-ac8c-45d1-92d1-1c24b50b26bf",
        "name": "Тестовая пластина",
        "designation": "CNMG 120408",
        "price": "500",
        "resource": "100",
        "resource_unit": "parts",
    }
    payload = {"items": [position]}
    assert client.patch(url, json=payload, headers=manager).status_code == 403
    for invalid in ([position, position], [{**position, "resource": "0"}]):
        assert (
            client.patch(url, json={"items": invalid}, headers=admin).status_code == 422
        )
    updated = client.patch(url, json=payload, headers=admin)
    assert updated.status_code == 200, updated.text
    assert updated.json() == {**basket, "items": [position]}
    assert updated.json() in client.get(path, headers=manager).json()
    assert client.patch(url, json={"tool_life_min": "60"}, headers=admin).json()[
        "items"
    ] == [position]
